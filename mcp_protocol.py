"""MCP Streamable HTTP (2025-03-26) JSON-RPC 2.0 handler + optional --stdio bridge."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import threading
from typing import Any, Callable, Optional
import urllib.error
import urllib.request
import uuid

from evidence import compute_evidence
from store import BridgeStore, VALID_CLAIMED_OUTCOMES

MCP_PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "humanloop-bridge", "version": "0.1.0"}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "hl_attach",
        "description": (
            "登记或绑定当前 Agent 会话到 HumanLoop Bridge，返回 session_id、当前断点模式与分支上下文。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_dir": {"type": "string", "description": "当前任务工作目录的绝对路径。"},
                "title": {"type": "string", "description": "会话标题（可选）。"},
                "agent_kind": {"type": "string", "description": "宿主 Agent 名称，如 dsh / claude / codex。", "default": "dsh"},
                "session_id": {"type": "string", "description": "可选，显式指定 HumanLoop 会话 ID。"},
                "external_session_id": {"type": "string", "description": "可选，宿主自身的会话 ID。"},
            },
            "required": ["workspace_dir"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hl_checkpoint",
        "description": (
            "提交结构化阶段检查点卡片：自动对工作区拍内容寻址快照、汇总区间客观证据与偏差提示；"
            "若会话处于断点模式则阻塞等待操作员审批，并将人工指导作为工具结果返回。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "本阶段检查点简短标题（6-16字，言简意赅，勿写长段落或清单）。"},
                "problem": {"type": "string", "description": "当前面临的问题、假设或子目标。"},
                "plan": {"type": "string", "description": "下一阶段计划执行的关键动作。"},
                "claimed_outcome": {
                    "type": "string",
                    "enum": sorted(VALID_CLAIMED_OUTCOMES),
                    "description": "本阶段自评结果：in_progress / milestone_passed / blocked / completed。",
                    "default": "in_progress",
                },
                "verified_facts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "已通过命令或代码核实的客观事实列表。",
                },
                "open_questions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "需要人工拍板或仍待验证的问题列表。",
                },
                "evidence_summary": {"type": "string", "description": "补充的文字证据摘要（可选）。"},
                "workspace_dir": {"type": "string", "description": "任务工作目录（首次或未绑定时必填）。"},
                "session_id": {"type": "string", "description": "可选，显式指定会话 ID。"},
                "external_session_id": {"type": "string", "description": "可选，宿主会话 ID。"},
                "blocking": {"type": "boolean", "description": "是否按当前断点模式挂起等待人工审批。", "default": True},
                "wait_seconds": {
                    "type": "number",
                    "description": "单次阻塞保活等待上限秒数（默认 1800，SSE 保活不消耗 LLM token）。",
                    "default": 1800,
                },
            },
            "required": ["title", "problem", "plan"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hl_wait_decision",
        "description": (
            "断连兜底工具：当 hl_checkpoint 因网络/客户端超时返回 waiting_human 时，"
            "调用本工具继续等待操作员对指定 checkpoint_id 的审批决定。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "checkpoint_id": {"type": "string", "description": "等待审批的卡片 ID，如 C01。"},
                "session_id": {"type": "string", "description": "可选，会话 ID。"},
                "workspace_dir": {"type": "string", "description": "可选，工作目录。"},
                "wait_seconds": {"type": "number", "description": "单次等待上限秒数（默认 45，最大 45，避免触发宿主 60 秒超时；超时后自动挂起并在审批后自动唤醒）。", "default": 45},
            },
            "required": ["checkpoint_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hl_branch_context",
        "description": "读取当前分支的父会话、分叉卡片、客观证据摘要与操作员分支指导。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "可选，会话 ID。"},
                "workspace_dir": {"type": "string", "description": "可选，工作目录。"},
            },
            "additionalProperties": False,
        },
    },
]


TOOL_DEFINITIONS.extend([
    {"name":"hl_architecture","description":"可选：为当前主计划附三行架构自述（状态位置、复用模块、并发/失败处理），不适用须说明理由。不审批计划，不改变合同或执行工具；从hl_progress读取plan_revision与已有附件版本。",
     "inputSchema":{"type":"object","properties":{"session_id":{"type":"string"},"plan_revision":{"type":"integer"},"expected_attachment_revision":{"type":"integer"},"request_id":{"type":"string"},"lines":{"type":"object","properties":{k:{"type":"object","properties":{"applicability":{"type":"string","enum":["applicable","not_applicable"]},"text":{"type":"string","minLength":1,"maxLength":1200}},"required":["applicability","text"],"additionalProperties":False} for k in ("state","reuse","failure")},"required":["state","reuse","failure"],"additionalProperties":False}},"required":["session_id","plan_revision","expected_attachment_revision","request_id","lines"],"additionalProperties":False}},
    {"name":"hl_plan", "description":"提交1至max_steps个主计划步骤。必须先规划并经人工审批，才能执行命令或写文件。steps[].title必须言简意赅（6-16字短语）。next_window仅在本窗口全部完成后使用。提交后若waiting_human，调用hl_wait_decision等待审批。",
     "inputSchema":{"type":"object","properties":{"session_id":{"type":"string"},"workspace_dir":{"type":"string"},"external_session_id":{"type":"string"},"base_revision":{"type":"integer"},"next_window":{"type":"boolean"},"reason":{"type":"string"},"steps":{"type":"array","minItems":1,"items":{"type":"object","properties":{"step_id":{"type":"string"},"title":{"type":"string","description":"步骤简短标题（6-16字，言简意赅，动词开头，勿写长句或清单；验收细节放done_when）"},"done_when":{"type":"string","description":"清晰的验收标准"}},"required":["step_id","title","done_when"],"additionalProperties":False}}},"required":["base_revision","steps"],"additionalProperties":False}},
    {"name":"hl_progress", "description":"读取当前主计划、门禁、指导；可轻量声明同时推进哪些active_step_ids，不暂停、不解除审批。一次性指导按ID确认后不再当作待执行指导。",
     "inputSchema":{"type":"object","properties":{"session_id":{"type":"string"},"plan_revision":{"type":"integer"},"active_step_ids":{"type":"array","items":{"type":"string"}},"ack_ids":{"type":"array","items":{"type":"string"}}},"additionalProperties":False}}
])
for definition in TOOL_DEFINITIONS:
    if definition["name"] == "hl_checkpoint":
        definition["inputSchema"]["properties"].update({
            "plan_revision":{"type":"integer"},
            "active_step_ids":{"type":"array","items":{"type":"string"}},
            "updates":{"type":"array","items":{"type":"object","properties":{"step_id":{"type":"string"},"status":{"type":"string","enum":["pending","in_progress","completed","blocked","abandoned"]},"title":{"type":"string","description":"本步打卡简短标题（6-16字，言简意赅）"},"summary":{"type":"string","description":"本步进展简述（1-2句，详细说明放正文）"},"outputs":{"type":"array","items":{"type":"string"}},"blocker":{"type":"string"}},"required":["step_id","status","summary"],"additionalProperties":False}}
        })

def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _tool_text_result(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        "structuredContent": payload,
        "isError": is_error,
    }


for _tool in TOOL_DEFINITIONS:
    _props = _tool['inputSchema']['properties']
    _props['run_id'] = {'type':'string','description':'受控Task的当前Run，hl_progress返回。'}
    _props['epoch'] = {'type':'integer','description':'当前宿主观测epoch，hl_progress返回。'}


class McpHandler:
    """Stateless-friendly MCP JSON-RPC dispatcher with Mcp-Session-Id & SSE keepalive support."""

    def __init__(self, store: BridgeStore, *, keepalive_interval: float = 15.0) -> None:
        self.store = store
        self.keepalive_interval = keepalive_interval
        self._lock = threading.Lock()
        self._mcp_sessions: dict[str, dict[str, Any]] = {}

    def delete_session(self, mcp_session_id: Optional[str]) -> bool:
        if not mcp_session_id:
            return False
        with self._lock:
            return self._mcp_sessions.pop(mcp_session_id, None) is not None

    def has_session(self, mcp_session_id: Optional[str]) -> bool:
        if not mcp_session_id:
            return False
        with self._lock:
            return mcp_session_id in self._mcp_sessions

    def handle_message(
        self,
        body: Any,
        *,
        mcp_session_id: Optional[str] = None,
        default_session_id: Optional[str] = None,
        default_workspace: Optional[str] = None,
        accept_sse: bool = False,
        start_sse: Optional[Callable[[dict[str, str]], None]] = None,
        write_sse_comment: Optional[Callable[[str], None]] = None,
        write_sse_json: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> tuple[int, dict[str, str], Optional[dict[str, Any]], bool]:
        """Process one JSON-RPC message.

        Returns (http_status, extra_headers, response_json_or_none, streamed_via_sse).
        """
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
            return 400, {}, _jsonrpc_error(None, -32600, "Invalid JSON-RPC 2.0 request"), False

        method = body.get("method")
        has_id = "id" in body and body.get("id") is not None
        req_id = body.get("id")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}

        # Notifications have no id -> MUST return 202 Accepted with empty body per MCP Streamable HTTP spec
        if not has_id:
            if method == "notifications/initialized" and mcp_session_id:
                with self._lock:
                    if mcp_session_id in self._mcp_sessions:
                        self._mcp_sessions[mcp_session_id]["initialized"] = True
            return 202, {}, None, False

        if method == "initialize":
            new_mcp_sid = uuid.uuid4().hex
            with self._lock:
                self._mcp_sessions[new_mcp_sid] = {
                    "initialized": False,
                    "client_info": params.get("clientInfo") or {},
                }
            result = {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": (
                    "在关键阶段完成或准备做重大改动前，请调用 hl_checkpoint 提交结构化卡片并等待人工审批。"
                ),
            }
            return 200, {"Mcp-Session-Id": new_mcp_sid}, _jsonrpc_result(req_id, result), False

        if method == "ping":
            return 200, {}, _jsonrpc_result(req_id, {}), False

        if method == "tools/list":
            return 200, {}, _jsonrpc_result(req_id, {"tools": TOOL_DEFINITIONS}), False

        if method == "tools/call":
            return self._handle_tool_call(
                req_id=req_id,
                params=params,
                mcp_session_id=mcp_session_id,
                default_session_id=default_session_id,
                default_workspace=default_workspace,
                accept_sse=accept_sse,
                start_sse=start_sse,
                write_sse_comment=write_sse_comment,
                write_sse_json=write_sse_json,
            )

        return 200, {}, _jsonrpc_error(req_id, -32601, f"Method not found: {method}"), False

    def _handle_tool_call(
        self,
        *,
        req_id: Any,
        params: dict[str, Any],
        mcp_session_id: Optional[str],
        default_session_id: Optional[str],
        default_workspace: Optional[str],
        accept_sse: bool,
        start_sse: Optional[Callable[[dict[str, str]], None]],
        write_sse_comment: Optional[Callable[[str], None]],
        write_sse_json: Optional[Callable[[dict[str, Any]], None]],
    ) -> tuple[int, dict[str, str], Optional[dict[str, Any]], bool]:
        name = str(params.get("name") or "")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        meta_param = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        progress_token = meta_param.get("progressToken")

        sid_hint = args.get("session_id") or default_session_id
        ws_hint = args.get("workspace_dir") or default_workspace
        ext_sid_hint = args.get("external_session_id")
        headers = {"Mcp-Session-Id": mcp_session_id} if mcp_session_id else {}

        try:
            if sid_hint and self.store.tasks.row('tasks',sid_hint):
                mutating = name in ('hl_plan','hl_checkpoint','hl_architecture') or (name=='hl_progress' and (args.get('active_step_ids') is not None or args.get('ack_ids')))
                if mutating:
                    self.store.tasks.assert_control(sid_hint,args.get('run_id'),args.get('epoch'),require_fence=True)
            if name=='hl_architecture':
                allowed={'session_id','run_id','epoch','plan_revision','expected_attachment_revision','request_id','lines'}
                if set(args)-allowed or not sid_hint or not self.store.tasks.is_task(sid_hint):raise ValueError('architecture_requires_active_task_and_known_fields')
                rt=self.store.tasks
                with rt.tx():
                    rt.assert_control(sid_hint,args.get('run_id'),args.get('epoch'),require_fence=True)
                    c=rt.controls.state(sid_hint)
                    body={k:args.get(k) for k in ('request_id','run_id','epoch','plan_revision','expected_attachment_revision','lines')}
                    body['binding_revision']=c['binding_revision']
                    payload=rt.reviews.save_architecture(sid_hint,body,origin='model_self_report_not_verified')
                return 200,headers,_jsonrpc_result(req_id,_tool_text_result(payload)),False
            if name in ("hl_plan", "hl_progress"):
                meta = self.store.resolve_or_create_session(session_id=sid_hint, external_session_id=ext_sid_hint, workspace_dir=ws_hint, mcp_session_id=mcp_session_id)
                sid = meta["session_id"]
                if meta.get('task_id') and (name=='hl_plan' or args.get('active_step_ids') is not None or args.get('ack_ids')):
                    self.store.tasks.assert_control(sid,args.get('run_id'),args.get('epoch'),require_fence=True)
                if name == "hl_plan":
                    payload = self.store.planning.plan(sid, args.get("steps"), args.get("base_revision"), args.get("next_window", False), args.get("reason", ""))
                    if payload.get("waiting_human"):
                        payload["status"] = "waiting_human"
                        payload["instruction"] = "Call hl_wait_decision with this checkpoint_id. No execution before approval."
                else:
                    payload = self.store.planning.progress(sid, args.get("plan_revision"), args.get("active_step_ids"), args.get("ack_ids"))
                    payload['control_context'] = self.store.planning.context(sid)
                return 200, headers, _jsonrpc_result(req_id, _tool_text_result(payload)), False
            if name == "hl_attach":
                if not ws_hint:
                    return 200, headers, _jsonrpc_result(req_id, _tool_text_result({"error": "workspace_dir is required"}, is_error=True)), False
                meta = self.store.resolve_or_create_session(
                    session_id=sid_hint,
                    external_session_id=ext_sid_hint,
                    workspace_dir=ws_hint,
                    mcp_session_id=mcp_session_id,
                    title=args.get("title"),
                    agent_kind=str(args.get("agent_kind") or "dsh"),
                )
                payload = {
                    "status": "attached",
                    "session_id": meta["session_id"],
                    "workspace_dir": meta.get("workspace_dir"),
                    "breakpoint_mode": meta["breakpoint"].get("mode"),
                    "parent_session_id": meta.get("parent_session_id"),
                    "parent_checkpoint_id": meta.get("parent_checkpoint_id"),
                    "branch_guidance": meta.get("branch_guidance", ""),
                    "workflow": meta.get("workflow"),
                }
                return 200, headers, _jsonrpc_result(req_id, _tool_text_result(payload)), False

            if name == "hl_branch_context":
                from continuation_build import read_branch_handoff
                meta = self.store.resolve_or_create_session(
                    session_id=sid_hint,
                    workspace_dir=ws_hint,
                    mcp_session_id=mcp_session_id,
                )
                parent_sid = meta.get("parent_session_id")
                parent_cid = meta.get("parent_checkpoint_id")
                parent_card = None
                if parent_sid and parent_cid:
                    try:
                        c = self.store.get_card(parent_sid, parent_cid)
                        parent_card = {
                            "card_id": c["card_id"],
                            "title": c.get("title"),
                            "problem": c.get("problem"),
                            "plan": c.get("plan"),
                            "claimed_outcome": c.get("claimed_outcome"),
                            "verified_facts": c.get("verified_facts", []),
                            "open_questions": c.get("open_questions", []),
                            "objective_evidence": c.get("objective_evidence", {}),
                        }
                    except KeyError:
                        parent_card = None
                payload = {
                    "session_id": meta["session_id"],
                    "is_branch": bool(parent_sid),
                    "parent_session_id": parent_sid,
                    "parent_checkpoint_id": parent_cid,
                    "branch_guidance": meta.get("branch_guidance", ""),
                    "parent_card": parent_card,
                    "lineage": self.store.family_lineage(meta["session_id"]),
                    "handoff": read_branch_handoff(self.store, meta['session_id']),
                }
                return 200, headers, _jsonrpc_result(req_id, _tool_text_result(payload)), False

            if name == "hl_checkpoint":
                title = str(args.get("title") or "").strip()
                problem = str(args.get("problem") or "").strip()
                plan = str(args.get("plan") or "").strip()
                if not title or not problem or not plan:
                    return 200, headers, _jsonrpc_result(
                        req_id,
                        _tool_text_result({"error": "title, problem, and plan are required"}, is_error=True),
                    ), False
                claimed_outcome = str(args.get("claimed_outcome") or "in_progress")
                verified_facts = args.get("verified_facts") if isinstance(args.get("verified_facts"), list) else []
                open_questions = args.get("open_questions") if isinstance(args.get("open_questions"), list) else []
                evidence_summary = str(args.get("evidence_summary") or "")
                blocking = bool(args.get("blocking", True))
                wait_seconds = min(float(args.get("wait_seconds", 45.0)), 45.0)

                resolved = self.store.resolve_or_create_session(session_id=sid_hint, external_session_id=ext_sid_hint, workspace_dir=ws_hint, mcp_session_id=mcp_session_id)
                if resolved.get('task_id'):
                    self.store.tasks.assert_control(resolved['session_id'],args.get('run_id'),args.get('epoch'),require_fence=True)
                if resolved.get("workflow"):
                    sid = resolved["session_id"]
                    cid = self.store.planning.checkpoint(sid, args.get("plan_revision"), args.get("updates"), args.get("active_step_ids"),
                        title=title, problem=problem, plan=plan, claimed_outcome=claimed_outcome,
                        verified_facts=verified_facts, open_questions=open_questions, evidence_summary=evidence_summary,
                        evidence_builder=compute_evidence)
                    card = self.store.get_card(sid, cid)
                    waiter = self.store._waiters.get((sid, cid))
                else:
                    card, waiter = self.store.submit_checkpoint(
                        title=title,
                        problem=problem,
                        plan=plan,
                        claimed_outcome=claimed_outcome,
                        verified_facts=[str(x) for x in verified_facts],
                        open_questions=[str(x) for x in open_questions],
                        evidence_summary=evidence_summary,
                        workspace_dir=ws_hint,
                        blocking=blocking,
                        session_id=sid_hint,
                        external_session_id=ext_sid_hint,
                        mcp_session_id=mcp_session_id,
                        evidence_builder=compute_evidence,
                    )
                sid = card["session_id"]
                cid = card["card_id"]

                if waiter is None:
                    payload = {
                        "status": "auto_continued",
                        "session_id": sid,
                        "checkpoint_id": cid,
                        "action": "continue",
                        "guidance": "",
                        "discrepancy_flags": card.get("objective_evidence", {}).get("discrepancy_flags", []),
                    }
                    return 200, headers, _jsonrpc_result(req_id, _tool_text_result(payload)), False

                return self._wait_and_respond(
                    req_id=req_id,
                    sid=sid,
                    cid=cid,
                    wait_seconds=wait_seconds,
                    count_empty_wait=False,
                    extra_payload={
                        "discrepancy_flags": card.get("objective_evidence", {}).get("discrepancy_flags", []),
                    },
                    headers=headers,
                    accept_sse=accept_sse,
                    progress_token=progress_token,
                    start_sse=start_sse,
                    write_sse_comment=write_sse_comment,
                    write_sse_json=write_sse_json,
                )

            if name == "hl_wait_decision":
                cid = str(args.get("checkpoint_id") or "").strip()
                if not cid:
                    return 200, headers, _jsonrpc_result(
                        req_id,
                        _tool_text_result({"error": "checkpoint_id is required"}, is_error=True),
                    ), False
                meta = self.store.resolve_or_create_session(
                    session_id=sid_hint,
                    workspace_dir=ws_hint,
                    mcp_session_id=mcp_session_id,
                )
                wait_seconds = min(float(args.get("wait_seconds", 45.0)), 45.0)
                return self._wait_and_respond(
                    req_id=req_id,
                    sid=meta["session_id"],
                    cid=cid,
                    wait_seconds=wait_seconds,
                    count_empty_wait=True,
                    extra_payload={},
                    headers=headers,
                    accept_sse=accept_sse,
                    progress_token=progress_token,
                    start_sse=start_sse,
                    write_sse_comment=write_sse_comment,
                    write_sse_json=write_sse_json,
                )

            return 200, headers, _jsonrpc_error(req_id, -32602, f"Unknown tool: {name}"), False
        except (ValueError, KeyError) as exc:
            return 200, headers, _jsonrpc_result(req_id, _tool_text_result({"error": str(exc)}, is_error=True)), False

    def _wait_and_respond(
        self,
        *,
        req_id: Any,
        sid: str,
        cid: str,
        wait_seconds: float,
        count_empty_wait: bool,
        extra_payload: dict[str, Any],
        headers: dict[str, str],
        accept_sse: bool,
        progress_token: Any,
        start_sse: Optional[Callable[[dict[str, str]], None]],
        write_sse_comment: Optional[Callable[[str], None]],
        write_sse_json: Optional[Callable[[dict[str, Any]], None]],
    ) -> tuple[int, dict[str, str], Optional[dict[str, Any]], bool]:
        use_sse = bool(accept_sse and start_sse and write_sse_comment and write_sse_json)
        if use_sse:
            assert start_sse is not None and write_sse_comment is not None and write_sse_json is not None
            start_sse(headers)
            write_sse_comment(f"waiting human decision for {sid}/{cid}")

            def on_tick(elapsed: float, total: float) -> None:
                write_sse_comment(f"keepalive elapsed={int(elapsed)}s")
                if progress_token is not None:
                    write_sse_json({
                        "jsonrpc": "2.0",
                        "method": "notifications/progress",
                        "params": {
                            "progressToken": progress_token,
                            "progress": round(elapsed, 1),
                            "total": round(total, 1),
                            "message": f"Waiting for operator decision on {cid}",
                        },
                    })

            decision = self.store.wait_for_decision(
                sid,
                cid,
                wait_seconds=wait_seconds,
                tick_interval=self.keepalive_interval,
                on_tick=on_tick,
                count_empty_wait=count_empty_wait,
            )
            payload = {**extra_payload, **decision, "workflow": self.store.planning.context(sid)}
            if payload["workflow"]:
                payload["guidance"] = ""
            write_sse_json(_jsonrpc_result(req_id, _tool_text_result(payload)))
            return 200, headers, None, True

        decision = self.store.wait_for_decision(
            sid,
            cid,
            wait_seconds=wait_seconds,
            tick_interval=self.keepalive_interval,
            on_tick=None,
            count_empty_wait=count_empty_wait,
        )
        payload = {**extra_payload, **decision, "workflow": self.store.planning.context(sid)}
        if payload["workflow"]:
            payload["guidance"] = ""
        return 200, headers, _jsonrpc_result(req_id, _tool_text_result(payload)), False


def _run_stdio_bridge(server_url: str, token: Optional[str], session_id: Optional[str]) -> int:
    """Thin stdio -> Streamable HTTP MCP bridge for hosts that only support stdio transport."""
    endpoint = server_url.rstrip("/") + "/mcp"
    mcp_sid: Optional[str] = None
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if token:
            req_headers["X-HLB-Token"] = token
        if session_id:
            req_headers["X-HLB-Session"] = session_id
        if mcp_sid:
            req_headers["Mcp-Session-Id"] = mcp_sid
        req = urllib.request.Request(endpoint, data=line.encode("utf-8"), headers=req_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=3700) as resp:
                hdr_sid = resp.headers.get("Mcp-Session-Id")
                if hdr_sid:
                    mcp_sid = hdr_sid
                if resp.status == 202:
                    continue
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/event-stream" in ctype:
                    for b_line in resp:
                        text = b_line.decode("utf-8", errors="replace").strip()
                        if text.startswith("data:"):
                            data_str = text[5:].strip()
                            if data_str:
                                sys.stdout.write(data_str + "\n")
                                sys.stdout.flush()
                else:
                    body = resp.read().decode("utf-8", errors="replace").strip()
                    if body:
                        sys.stdout.write(body + "\n")
                        sys.stdout.flush()
        except urllib.error.URLError as exc:
            try:
                parsed = json.loads(line)
                req_id = parsed.get("id")
            except ValueError:
                req_id = None
            if req_id is not None:
                sys.stdout.write(json.dumps(_jsonrpc_error(req_id, -32000, f"bridge unreachable: {exc}")) + "\n")
                sys.stdout.flush()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="HumanLoop Bridge MCP stdio proxy")
    parser.add_argument("--stdio", action="store_true", help="Run as stdio MCP bridge forwarding to HTTP server")
    parser.add_argument("--server", default=os.environ.get("HLB_SERVER_URL", "http://127.0.0.1:8777"))
    parser.add_argument("--token", default=os.environ.get("HLB_TOKEN"))
    parser.add_argument("--token-file", default=os.environ.get("HLB_TOKEN_FILE"))
    parser.add_argument("--session", default=os.environ.get("HLB_SESSION_ID"))
    args = parser.parse_args()
    if not args.stdio:
        parser.error("Use --stdio to run the stdio MCP bridge; otherwise run server.py")
    token = args.token
    if not token:
        tf = Path(args.token_file) if args.token_file else (Path(__file__).resolve().parent / ".runtime" / "auth.token")
        if tf.is_file():
            token = tf.read_text(encoding="utf-8").strip() or None
    return _run_stdio_bridge(args.server, token, args.session)


if __name__ == "__main__":
    raise SystemExit(main())
