# -*- coding: utf-8 -*-
"""Append-only ownership, mutable open blocks, immutable sealed observations."""
import copy
import secrets
from offline_trace.dataset import Redactor
from .grouping import command_features
from .privacy import discover

from .signals import (wire, digest, text_of, excerpt, decision_excerpt,
                      parse_arguments, analyze, result_facts, PIVOT, NEVER)

VERSION = "static-facts-v2.0"
HARD = {"turn/start", "turn/end", "compaction/summary", "context/reset", "branch/created",
        "environment/changed", "human/intervention", "todo/write", "workspace/changes", "plan/mode", "source/gap"}
PROTOCOL = {"step/start", "step/end", "job/registered", "job/settled", "request/header", "request/context", "permission/preset", "sandbox/mode", "approval/policy"}


class Distiller:
    def __init__(self, context=None, max_actions=16, max_block_events=64, redaction_key=None, max_group_targets=5):
        if type(max_actions) is not int or max_actions < 1 or type(max_block_events) is not int or max_block_events < 1:
            raise ValueError("block limits must be positive integers")
        self.context = copy.deepcopy(context or {})
        self.max_actions, self.max_block_events = max_actions, max_block_events
        if type(max_group_targets) is not int or max_group_targets < 1:
            raise ValueError("max_group_targets must be a positive integer")
        self.max_group_targets = max_group_targets
        self.dataset_id = self.context.get("dataset_id")
        self.session_id = self.context.get("session_id")
        self.first_seq, self.cursor, self.turn, self.context_epoch = None, None, None, 0
        self.blocks, self.evidence, self.actions, self.issues = [], {}, {}, {}
        self.tasks, self.todos, self.todo_deltas, self.unverified_changes = [], None, [], {}
        self.verified_facts, self.gaps, self.ambiguities = [], [], []
        self._open, self._protocol, self._event_hashes = None, None, {}
        self.redactor = Redactor(redaction_key if redaction_key is not None else secrets.token_bytes(32))
        self.model_text_sources = {}
        self.model_command_sources = {}
        self.model_task_sources = {}

    def _seal(self, block):
        if block is not None and block["state"] == "open":
            block["state"] = "sealed"
            block["revision"] += 1
            block["sealed_sha256"] = digest({k: v for k, v in block.items() if k != "sealed_sha256"})

    def seal(self):
        """Explicit end-of-input boundary. Never consults a wall clock."""
        self._seal(self._open)
        self._seal(self._protocol)
        self._open = self._protocol = None

    def _new(self, kind, key, hidden=False):
        block = dict(id="B%07d" % (len(self.blocks) + 1), revision=0, state="open", sealed_sha256=None,
                     kind=kind, merge_key=key, hidden=hidden, scope=dict(turn=self.turn, context_epoch=self.context_epoch),
                     owned_event_ids=[], seq_range=[self.cursor, self.cursor], actions=[], observations=[],
                     decision_cues=[], changes=[], todo_delta=[], title="", omissions=[])
        self.blocks.append(block)
        return block

    def _choose(self, kind, key, boundary=False, hidden=False):
        attr = "_protocol" if hidden else "_open"
        current = getattr(self, attr)
        if current and (boundary or len(current["owned_event_ids"]) >= self.max_block_events or
                        (not hidden and kind != "narrative" and current["kind"] not in ("narrative", kind)) or
                        (not hidden and current["merge_key"] not in (None, key) and kind != "narrative") or
                        sum(a.get("record_kind") == "call" for a in current["actions"]) >= self.max_actions):
            self._seal(current)
            current = None
        if current is None:
            current = self._new(kind, key, hidden)
            setattr(self, attr, current)
        elif current["kind"] == "narrative" and kind != "narrative":
            current.update(kind=kind, merge_key=key)
        return current

    def _touch(self, block, event_id):
        block["owned_event_ids"].append(event_id)
        block["seq_range"][1] = self.cursor
        block["revision"] += 1

    def _ref(self, field, value=None):
        ref = "E%d:%d" % (self.cursor, len(self.evidence["E%d" % self.cursor]["fields"]))
        item = dict(ref=ref, event_id="E%d" % self.cursor, observed_seq=self.cursor, field=field)
        if value is not None:
            item["excerpt"] = value
        self.evidence[item["event_id"]]["fields"].append(item)
        return ref

    def ingest(self, envelope):
        if not isinstance(envelope, dict) or envelope.get("schema") != "humanloop.raw-event/v1":
            raise ValueError("expected full humanloop.raw-event/v1 envelope")
        raw = envelope.get("payload")
        if not isinstance(raw, dict) or type(raw.get("seq")) is not int or raw["seq"] < 0 or raw["seq"] != envelope.get("native_seq"):
            raise ValueError("invalid native seq/payload")
        seq = raw["seq"]
        ds = envelope.get("dataset_id")
        if self.dataset_id is not None and ds != self.dataset_id:
            raise ValueError("dataset changed; reset required")
        fingerprint = digest(dict(payload=raw, source_ref=envelope.get("source_ref")))
        if seq in self._event_hashes:
            if self._event_hashes[seq] != fingerprint:
                raise ValueError("idempotency conflict")
            return dict(replayed=True, through_seq=self.cursor)
        if self.cursor is not None and seq != self.cursor + 1:
            raise ValueError("noncontiguous input; explicitly rebuild after seek")
        self.dataset_id, self.session_id = ds, envelope.get("session_id")
        self.first_seq = seq if self.first_seq is None else self.first_seq
        self.cursor = seq
        # Discover labeled values on the complete visible record, BEFORE excerpts.
        # Raw evidence remains untouched; only outgoing model packets are redacted.
        discover(self.redactor,raw)
        kind = raw.get("type", "unknown")
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        if kind == "turn/start":
            self.turn = data.get("turn")
        if kind in ("context/reset", "compaction/summary", "environment/changed", "branch/created", "workspace/changes"):
            self.context_epoch += 1
        event_id = "E%d" % seq
        self.evidence[event_id] = dict(id=event_id, seq=seq, native_type=kind, source_ref=copy.deepcopy(envelope.get("source_ref")), fields=[])
        if kind in HARD or kind in ("user/message", "human/intervention"):
            self.seal()
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        cid = data.get("callId", data.get("call_id", message.get("toolCallId")))
        if not cid and isinstance(message.get("source"), dict):
            cid = message["source"].get("callId")
        cid = cid if isinstance(cid, str) and cid else None
        action_key = wire([data.get("turn", self.turn), cid]) if cid else "anonymous:%d" % seq
        if kind == "tool/call":
            args = parse_arguments(data.get("arguments", data.get("input", {})))
            analysis = analyze(data.get("name", data.get("tool")), args)
            analysis.update(command_features(data.get("name", data.get("tool")), args))
            ref = self._ref("/data/arguments" if "arguments" in data else "/data/input", excerpt(wire(args), 1200, salient=NEVER))
            action = self.actions.setdefault(action_key, dict(id="A%d" % seq, call_id=cid, turn=data.get("turn", self.turn), call_refs=[], result_refs=[], state="pending", analysis=analysis, facts=None, call_seq=None, result_seq=None))
            action["call_refs"].append(ref)
            command=args.get('command',args.get('cmd',''))
            self.model_command_sources[action['id']]=command if isinstance(command,str) else ''
            if analysis["family"] == "plan_request":
                action["requested_todos"] = copy.deepcopy(args.get("todos", args.get("items")))
                self.seal()
            if action["call_seq"] is None:
                action["call_seq"] = seq
            if len(action["call_refs"]) != 1 or action["result_refs"]:
                action["state"] = "ambiguous"
                self.ambiguities.append(dict(kind="duplicate_or_reversed_call", event_id=event_id))
            current = self._open
            targets = {t["value"] for t in analysis["targets"] if t["kind"] == "file"}
            prior_targets = {t["value"] for a in current["actions"] for t in a["analysis"]["targets"] if t["kind"] == "file"} if current else set()
            join_loop = (current and current["kind"] in ("edit", "edit_verify_loop") and analysis["family"] in ("edit", "verify")
                         and (analysis["family"] == "verify" or current["kind"] == "edit_verify_loop")
                         and analysis["parse_complete"] and targets and targets == prior_targets
                         and all(any(r["record_kind"] == "result" and r["action_id"] == c["action_id"] and r.get("association") == "returned" for r in current["actions"]) for c in current["actions"] if c["record_kind"] == "call")
                         and sum(a.get("record_kind") == "call" for a in current["actions"]) < self.max_actions
                         and len(current["owned_event_ids"]) < self.max_block_events and action["state"] == "pending")
            if join_loop:
                block = current
                block["kind"] = "edit_verify_loop"
            else:
                block = self._choose(analysis["family"], analysis["merge_key"], boundary=not analysis["parse_complete"] or cid is None)
            block["actions"].append(dict(record_kind="call", seq=seq, action_id=action["id"], call_id=cid, analysis=analysis, source_refs=[ref], execution="pending_result"))
        elif kind == "tool/result":
            action = self.actions.get(action_key)
            analysis = action["analysis"] if action else analyze(data.get("name"), {})
            facts = result_facts(data, analysis)
            output_field = next(("/data/" + k for k in ("output", "stdout", "result", "content") if data.get(k) is not None), None)
            if output_field is None:
                output_field = "/data/message/content" if "content" in message else "/data/message/text" if "text" in message else "/data/error" if "error" in data else "/data"
            ref = self._ref(output_field, dict(output=facts["output"], execution=facts["execution"]))
            from .signals import output_of
            self.model_text_sources[ref] = output_of(data)
            stderr_ref = self._ref("/data/stderr") if data.get("stderr") is not None else self._ref("/data/message/stderr") if message.get("stderr") is not None else None
            if stderr_ref:self.model_text_sources[stderr_ref]=self.model_text_sources[ref]
            result_refs = [ref] + ([stderr_ref] if stderr_ref else [])
            if action is None:
                action = dict(id="A%d" % seq, call_id=cid, turn=data.get("turn", self.turn), call_refs=[], result_refs=[], state="unmatched", analysis=analysis, facts=None, call_seq=None, result_seq=None)
                self.actions[action_key] = action
            action["result_refs"].append(ref)
            action["result_seq"] = seq
            valid = len(action["call_refs"]) == len(action["result_refs"]) == 1 and action["call_seq"] < seq
            action["state"] = "returned" if valid else "ambiguous" if action["call_refs"] else "unmatched"
            action["facts"] = facts
            if not valid:
                self.ambiguities.append(dict(kind=action["state"], event_id=event_id))
            same_open = bool(valid and self._open and any(a["action_id"] == action["id"] and a["record_kind"] == "call" for a in self._open["actions"]))
            block = self._open if same_open else self._choose("result_observation", digest([action["id"], seq]), boundary=True)
            block["actions"].append(dict(record_kind="result", seq=seq, action_id=action["id"], call_id=cid, association=action["state"],
                                         call_context_refs=list(action["call_refs"]), source_refs=result_refs, analysis=analysis, **facts))
            for obs in facts["observations"]:
                block["observations"].append(dict(seq=seq, source_refs=result_refs, **obs))
            for change in facts["diffs"]:
                full_hunk=change.pop('_private_full_text',change['native']['text'])
                cref = self._ref("/data/meta/diffs", change["native"])
                self.model_text_sources[cref]=full_hunk
                change = dict(change, seq=seq, source_refs=[cref])
                block["changes"].append(change)
                self.unverified_changes[str(change["path"]) or "unknown"] = change
            self._update_issues(action, facts, result_refs, valid)
            if valid and action.get("requested_todos") is not None and facts["execution"]["state"] == "returned_no_error":
                old = self.todos
                self.todos = dict(seq=seq, items=copy.deepcopy(action["requested_todos"]), source_refs=list(action["call_refs"]) + result_refs,
                                  basis="successful_native_todo_tool_return_not_user_approval")
                delta = dict(seq=seq, before=copy.deepcopy(old), after=copy.deepcopy(self.todos), matching_basis="native_id_only; missing IDs are not invented")
                self.todo_deltas.append(delta)
                block["kind"] = "plan_change"
                block["todo_delta"].append(delta)
        elif kind in ("assistant/message", "user/message"):
            content = message.get("content", data.get("content", data.get("text", "")))
            parts = content if isinstance(content, list) else [dict(type="text", text=content)]
            cues = []
            for i, part in enumerate(parts):
                if not isinstance(part, dict) or part.get("type") not in ("text", "reasoning"):
                    continue
                text = part.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                field = "/data/message/content" if "content" in message else "/data/content" if "content" in data else "/data/text"
                if isinstance(content, list):
                    field += "/%d/text" % i
                ref = self._ref(field, decision_excerpt(text))
                self.model_text_sources[ref] = text
                cue = dict(seq=seq, basis="user_instruction" if kind == "user/message" else "recorded_reasoning" if part["type"] == "reasoning" else "model_text", source_refs=[ref], **decision_excerpt(text))
                cues.append(cue)
            pivot = any(PIVOT.search(s["text"]) for c in cues for s in c["spans"])
            block = self._choose("instruction" if kind == "user/message" else "narrative", None, boundary=kind == "user/message" or pivot)
            block["decision_cues"].extend(cues)
            if kind == "user/message" and cues:
                self.model_task_sources[seq]=text_of(content)
                self.tasks.append(dict(seq=seq, source_refs=[r for c in cues for r in c["source_refs"]], text=excerpt(text_of(content), 1600, salient=NEVER)))
        elif kind == "todo/write":
            value = data.get("todos", data.get("items", []))
            ref = self._ref("/data/todos" if "todos" in data else "/data/items" if "items" in data else "/data", copy.deepcopy(value))
            old = self.todos
            self.todos = dict(seq=seq, items=copy.deepcopy(value), source_refs=[ref])
            delta = dict(seq=seq, before=copy.deepcopy(old), after=copy.deepcopy(self.todos), matching_basis="native_id_only; missing IDs are not invented")
            self.todo_deltas.append(delta)
            block = self._choose("plan_change", None, boundary=True)
            block["todo_delta"].append(delta)
        else:
            hidden = kind in PROTOCOL or kind not in HARD
            block = self._choose("protocol" if hidden else "boundary", None, boundary=kind in HARD, hidden=hidden)
            if kind in HARD:
                ref = self._ref("/data", excerpt(wire(data), 1000))
                block["observations"].append(dict(seq=seq, kind="hard_boundary", native_type=kind, source_refs=[ref]))
            if kind == "source/gap":
                self.gaps.append(dict(seq=seq, source_event_id=event_id))
        self._touch(block, event_id)
        self._title(block)
        if kind in HARD or kind == "user/message" or block["kind"] == "plan_change":
            self.seal()
        self._event_hashes[seq] = fingerprint
        return dict(replayed=False, through_seq=self.cursor, block_id=block["id"], block_revision=block["revision"])

    def _update_issues(self, action, facts, refs, valid):
        analysis = action["analysis"]
        key = analysis["verification_key"] or analysis["merge_key"]
        issue_id = digest([action["turn"], self.context_epoch, key])[:24]
        if not valid:
            return
        if facts["observed_issue"] or facts["http_non_2xx_observed"]:
            issue = self.issues.setdefault(issue_id, dict(id=issue_id, state="unresolved", basis="observed_diagnostic_not_goal_verdict", target=analysis["targets"], verification_key=analysis["verification_key"], context_epoch=self.context_epoch, source_refs=[], observations=[], resolution=None))
            issue["state"] = "unresolved"
            issue["source_refs"].extend(refs)
            diagnostics = [d for o in facts["observations"] if o["kind"] == "diagnostics" for d in o["items"]]
            samples = diagnostics[:1] + diagnostics[-1:] if len(diagnostics) > 1 else diagnostics
            issue["observations"].append(dict(seq=self.cursor, execution=facts["execution"], diagnostics=facts["diagnostic_signatures"],
                                               diagnostic_examples=[dict(line=d["line"], text=d["text"][:600], omitted_characters=max(0, len(d["text"]) - 600)) for d in samples],
                                               http_trajectory=[s for o in facts["observations"] if o["kind"] == "http_status" for s in o["trajectory"]],
                                               test_summaries=[o for o in facts["observations"] if o["kind"] == "test_summary"],
                                               http_non_2xx=facts["http_non_2xx_observed"]))
            issue["resolution"] = None
        elif analysis["verification_key"] and analysis["parse_complete"] and facts["execution"]["exit_codes"] == [0]:
            # Same exact verification command only. This is not whole-task acceptance.
            if issue_id in self.issues:
                self.issues[issue_id].update(state="resolved_observation", resolution=dict(seq=self.cursor, source_refs=refs, basis="same_literal_verification_command_exit_zero_not_full_goal_acceptance"))
            self.verified_facts.append(dict(seq=self.cursor, source_refs=refs, kind="verification_command_exit_zero", verification_key=key, goal_verification="unknown"))

    def _title(self, block):
        labels = dict(read="查阅记录", edit="请求修改", edit_verify_loop="修改与同目标验证", verify="执行验证", probe="探测接口", shell="执行命令", unknown="工具动作", result_observation="旧调用的新返回", instruction="用户指导", narrative="模型自述", plan_change="原生计划变更", boundary="状态边界", protocol="协议事件")
        title = labels.get(block["kind"], block["kind"])
        calls = [a for a in block["actions"] if a["record_kind"] == "call"]
        targets = [t["value"] for a in block["actions"] for t in a["analysis"]["targets"]]
        if targets:
            title += " · " + str(targets[-1])[:130]
        if calls:
            title += " · %d 次调用" % len(calls)
        statuses = [code for o in block["observations"] if o["kind"] == "http_status" for code in o["trajectory"]]
        if statuses:
            runs = []
            for code in statuses:
                if runs and runs[-1][0] == code:
                    runs[-1][1] += 1
                else:
                    runs.append([code, 1])
            title += " · " + " → ".join(str(c) + ("×%d" % n if n > 1 else "") for c, n in runs)
        if any(a.get("observed_issue") for a in block["actions"]):
            title += " · 有诊断/失败观察"
        block["title"] = title

    def snapshot(self):
        owned = [e for b in self.blocks for e in b["owned_event_ids"]]
        if len(set(owned)) != len(owned) or set(owned) != set(self.evidence):
            raise ValueError("coverage_exactly_once failed")
        from .compression import project
        compact = project(self)
        return copy.deepcopy(dict(schema="humanloop.static-facts/v2", version=VERSION, dataset_id=self.dataset_id,
                                  through_seq=self.cursor, blocks=compact, canonical_blocks=self.blocks, actions=list(self.actions.values()),
                                  alias_map={g['id']:g['owned_event_ids'] for g in compact},
                                  memory=dict(issues=list(self.issues.values()), unverified_changes=list(self.unverified_changes.values()), verified_facts=self.verified_facts),
                                  tasks=self.tasks, todos=self.todos, ambiguities=self.ambiguities, gaps=self.gaps,
                                  statistics=dict(raw_events=len(self.evidence), fact_blocks=len(compact), canonical_visible_blocks=sum(not b["hidden"] for b in self.blocks), hidden_blocks=sum(b["hidden"] for b in self.blocks),
                                                  calls=sum(len(a["call_refs"]) for a in self.actions.values()), results=sum(len(a["result_refs"]) for a in self.actions.values()),
                                                  compact_blocks=len(compact), merged_call_groups=sum(g["call_count"] > 1 for g in compact),
                                                  pending_calls=sum(a["state"] == "pending" for a in self.actions.values()), coverage_exactly_once=True, model_calls=0)))
