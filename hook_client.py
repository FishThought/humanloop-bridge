#!/usr/bin/env python3
"""Zero-dependency Hook CLI for dsh (@deepseek-ai/dsh-hooks-claude-code), Claude Code, and Codex CLI."""

from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import sys
from typing import Any, Optional
import urllib.error
import urllib.request


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_stdin_json() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
    except Exception:
        return {}
    raw = raw.strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"raw": parsed}
    except ValueError:
        return {"raw": raw}


def _extract_payload(data: dict[str, Any]) -> dict[str, Any]:
    tool_name = data.get("tool_name") or data.get("toolName") or data.get("name") or ""
    tool_input = data.get("tool_input") if "tool_input" in data else data.get("toolInput")
    if "tool_response" in data:
        tool_response = data.get("tool_response")
    elif "toolResponse" in data:
        tool_response = data.get("toolResponse")
    elif "tool_output" in data:
        tool_response = data.get("tool_output")
    else:
        tool_response = data.get("result")

    ext_sid = data.get("session_id") or data.get("sessionId") or ""
    cwd = data.get("cwd") or data.get("workspace_dir") or os.getcwd()
    transcript = data.get("transcript_path") or data.get("transcriptPath") or None

    return {
        "tool_name": str(tool_name),
        "tool_input": tool_input,
        "tool_response": tool_response,
        "external_session_id": str(ext_sid) if ext_sid else None,
        "workspace_dir": str(cwd) if cwd else None,
        "transcript_path": str(transcript) if transcript else None,
        "hook_event_name": data.get("hook_event_name") or data.get("hookEventName") or None,
        "reason": data.get("reason") or "turn_stop",
    }


def _resolve_token(explicit: Optional[str], token_file: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit.strip() or None
    env_tok = os.environ.get("HLB_TOKEN", "").strip()
    if env_tok:
        return env_tok
    candidates = []
    if token_file:
        candidates.append(Path(token_file))
    env_tf = os.environ.get("HLB_TOKEN_FILE", "").strip()
    if env_tf:
        candidates.append(Path(env_tf))
    candidates.append(Path(__file__).resolve().parent / ".runtime" / "auth.token")
    for path in candidates:
        try:
            if path.is_file():
                val = path.read_text(encoding="utf-8").strip()
                if val:
                    return val
        except OSError:
            continue
    return None


def _record_capture_gap(cwd: Optional[str], event: str, payload: dict[str, Any], error: str) -> None:
    record = {
        "ts": _utc_now(),
        "kind": "capture_gap",
        "hook_event": event,
        "tool_name": payload.get("tool_name", ""),
        "external_session_id": payload.get("external_session_id"),
        "workspace_dir": cwd,
        "error": error[:300],
    }
    targets = []
    if cwd and Path(cwd).is_dir():
        targets.append(Path(cwd) / ".humanloop" / "capture_gaps.jsonl")
    targets.append(Path.home() / ".humanloop-bridge" / "capture_gaps.jsonl")
    for path in targets:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            return
        except OSError:
            continue


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="HumanLoop Bridge Hook Client")
    parser.add_argument("event", choices=["pre", "post", "stop"], help="Hook lifecycle phase")
    parser.add_argument("--server", default=os.environ.get("HLB_SERVER_URL", "http://127.0.0.1:8777"))
    parser.add_argument("--token", default=None)
    parser.add_argument("--token-file", default=None)
    parser.add_argument("--session", default=os.environ.get("HLB_SESSION_ID"))
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument(
        "--fail-closed",
        action="store_true",
        default=os.environ.get("HLB_FAIL_CLOSED", "").strip().lower() in ("1", "true", "yes"),
        help="Block tool execution (exit 2) when HumanLoop server is unreachable",
    )
    args = parser.parse_args(argv)

    raw = _read_stdin_json()
    payload = _extract_payload(raw)
    if args.session:
        payload["session_id"] = args.session

    token = _resolve_token(args.token, args.token_file)
    url = args.server.rstrip("/") + "/api/hooks/" + args.event
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-HLB-Token"] = token
    if args.session:
        headers["X-HLB-Session"] = args.session

    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            resp_body = resp.read().decode("utf-8", errors="replace").strip()
            result = json.loads(resp_body) if resp_body else {}
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        _record_capture_gap(payload.get("workspace_dir"), args.event, payload, str(exc))
        if args.fail_closed and args.event == "pre":
            sys.stderr.write(f"HumanLoop Bridge 不可达（fail-closed 模式），已阻止工具执行：{exc}\n")
            return 2
        return 0

    if args.event == "pre" and (result.get("allow") is False or result.get("decision") == "block"):
        reason = result.get("reason") or "HumanLoop 断点已触发，请先调用 hl_checkpoint。"
        sys.stderr.write(reason + "\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
