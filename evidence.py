"""Generic objective evidence engine (evidence-v1) aligned with Trace v0.3 candidate keypoints."""

from __future__ import annotations

import difflib
from typing import Any, Optional

from store import BridgeStore

EVIDENCE_SCHEMA = "evidence-v1"
MAX_DIFF_FILES = 12
MAX_DIFF_LINES_PER_FILE = 80
MAX_RECENT_ERRORS = 8


def _is_binary(data: bytes) -> bool:
    if not data:
        return False
    return b"\x00" in data[:4096]


def _compute_workspace_diff(
    store: BridgeStore,
    prev_manifest: Optional[dict[str, Any]],
    curr_manifest: dict[str, Any],
) -> dict[str, Any]:
    if not curr_manifest or not curr_manifest.get("available"):
        return {
            "basis": "unavailable",
            "added": [],
            "modified": [],
            "deleted": [],
            "patches": [],
            "skipped_count": len((curr_manifest or {}).get("skipped") or []),
        }

    curr_files: dict[str, dict[str, Any]] = curr_manifest.get("files") or {}
    if not prev_manifest or not prev_manifest.get("available"):
        return {
            "basis": "initial_snapshot",
            "added": sorted(curr_files.keys()),
            "modified": [],
            "deleted": [],
            "patches": [],
            "skipped_count": len(curr_manifest.get("skipped") or []),
        }

    prev_files: dict[str, dict[str, Any]] = prev_manifest.get("files") or {}
    prev_keys = set(prev_files.keys())
    curr_keys = set(curr_files.keys())

    added = sorted(curr_keys - prev_keys)
    deleted = sorted(prev_keys - curr_keys)
    modified = sorted(
        path for path in (prev_keys & curr_keys)
        if prev_files[path].get("sha256") != curr_files[path].get("sha256")
    )

    patches: list[dict[str, Any]] = []
    diff_targets = [(p, "modified") for p in modified] + [(p, "added") for p in added] + [(p, "deleted") for p in deleted]
    for path, change in diff_targets[:MAX_DIFF_FILES]:
        old_bytes = store.read_blob(prev_files[path]["sha256"]) if path in prev_files else b""
        new_bytes = store.read_blob(curr_files[path]["sha256"]) if path in curr_files else b""
        if _is_binary(old_bytes) or _is_binary(new_bytes):
            patches.append({"path": path, "change": change, "binary": True, "diff": ""})
            continue
        old_lines = old_bytes.decode("utf-8", errors="replace").splitlines()
        new_lines = new_bytes.decode("utf-8", errors="replace").splitlines()
        diff_lines = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                lineterm="",
                n=2,
            )
        )
        truncated = len(diff_lines) > MAX_DIFF_LINES_PER_FILE
        if truncated:
            diff_lines = diff_lines[:MAX_DIFF_LINES_PER_FILE] + ["... (diff truncated)"]
        patches.append({
            "path": path,
            "change": change,
            "binary": False,
            "truncated": truncated,
            "diff": "\n".join(diff_lines),
        })

    return {
        "basis": "snapshot_diff",
        "added": added,
        "modified": modified,
        "deleted": deleted,
        "patches": patches,
        "skipped_count": len(curr_manifest.get("skipped") or []),
    }


def _flag(
    code: str,
    severity: str,
    message: str,
    source_event_ids: list[str],
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "message": message,
        "basis": "static_rule",
        "validation_status": "candidate",
        "source_event_ids": list(source_event_ids),
    }


def compute_evidence(
    *,
    store: BridgeStore,
    since_card_id: Optional[str],
    events: list[dict[str, Any]],
    prev_manifest: Optional[dict[str, Any]],
    curr_manifest: dict[str, Any],
    claimed_outcome: str = "in_progress",
) -> dict[str, Any]:
    """Build deterministic objective evidence for the span between previous card and current checkpoint."""
    post_events = [e for e in events if e.get("type") == "hook_post"]
    task_posts = [e for e in post_events if (e.get("payload") or {}).get("category") != "humanloop"]
    compaction_events = [
        e for e in events
        if e.get("type") == "dsh_event"
        and str((e.get("payload") or {}).get("dsh_type", "")).startswith("compaction/")
    ]

    by_tool: dict[str, int] = {}
    by_category: dict[str, int] = {}
    recent_errors: list[dict[str, Any]] = []
    error_count = 0
    max_error_streak = 0
    cur_streak = 0
    streak_event_ids: list[str] = []
    best_streak_ids: list[str] = []

    last_write_idx = -1
    last_exec_idx = -1
    last_exec_event: Optional[dict[str, Any]] = None

    for idx, ev in enumerate(task_posts):
        p = ev.get("payload") or {}
        tool = p.get("bare_tool") or p.get("tool_name") or "unknown"
        cat = p.get("category") or "other"
        by_tool[tool] = by_tool.get(tool, 0) + 1
        by_category[cat] = by_category.get(cat, 0) + 1

        if cat == "write":
            last_write_idx = idx
        if cat == "exec":
            last_exec_idx = idx
            last_exec_event = ev

        if p.get("failed"):
            error_count += 1
            cur_streak += 1
            streak_event_ids.append(ev["event_id"])
            if cur_streak > max_error_streak:
                max_error_streak = cur_streak
                best_streak_ids = list(streak_event_ids)
            recent_errors.append({
                "event_id": ev["event_id"],
                "seq": ev.get("seq"),
                "tool": tool,
                "target": p.get("target", ""),
                "exit_code": p.get("exit_code"),
                "excerpt": (p.get("excerpt") or "")[:240],
            })
        else:
            cur_streak = 0
            streak_event_ids = []

    ws_diff = _compute_workspace_diff(store, prev_manifest, curr_manifest)
    has_file_mutations = bool(ws_diff["added"] or ws_diff["modified"] or ws_diff["deleted"])
    if ws_diff["basis"] == "initial_snapshot":
        # Initial snapshot lists pre-existing workspace files; rely on write tool calls for first card
        has_file_mutations = last_write_idx >= 0

    discrepancy_flags: list[dict[str, Any]] = []

    # Rule 1: consecutive tool failures >= 3
    if max_error_streak >= 3:
        discrepancy_flags.append(
            _flag(
                "consecutive_failures",
                "warning",
                f"区间内出现连续 {max_error_streak} 次工具执行失败。",
                best_streak_ids,
            )
        )

    # Rule 2: edits without subsequent verification command
    if (last_write_idx >= 0 and last_exec_idx < last_write_idx) or (
        ws_diff["basis"] == "snapshot_diff" and has_file_mutations and last_exec_idx < 0
    ):
        write_ids = [
            ev["event_id"] for ev in task_posts if (ev.get("payload") or {}).get("category") == "write"
        ][-5:]
        discrepancy_flags.append(
            _flag(
                "edits_without_verification",
                "warning",
                "工作区文件发生修改，但此后未观察到命令/测试执行验证。",
                write_ids,
            )
        )

    # Rule 3: read-only spin
    readonly_count = by_category.get("readonly", 0)
    action_count = sum(v for k, v in by_category.items() if k != "readonly")
    if readonly_count >= 12 and action_count == 0:
        discrepancy_flags.append(
            _flag(
                "read_only_spin",
                "info",
                f"区间内执行了 {readonly_count} 次只读工具调用，但无任何写入或命令执行。",
                [ev["event_id"] for ev in task_posts[-6:]],
            )
        )

    # Rule 4: structured claimed_outcome contradicts last execution failure
    if claimed_outcome in ("milestone_passed", "completed") and last_exec_event is not None:
        lp = last_exec_event.get("payload") or {}
        if lp.get("failed"):
            discrepancy_flags.append(
                _flag(
                    "claim_contradicts_last_exec",
                    "high",
                    f"卡片声明结果为 {claimed_outcome}，但区间内最后一次命令执行失败（exit_code={lp.get('exit_code')}）。",
                    [last_exec_event["event_id"]],
                )
            )

    # Rule 5: compaction occurred during span (from imported dsh log)
    if compaction_events:
        discrepancy_flags.append(
            _flag(
                "compaction_in_span",
                "info",
                f"关联日志显示本区间发生了 {len(compaction_events)} 次上下文压缩事件。",
                [e["event_id"] for e in compaction_events[:5]],
            )
        )

    return {
        "schema": EVIDENCE_SCHEMA,
        "span": {
            "since_card_id": since_card_id,
            "event_count": len(events),
            "task_tool_calls": len(task_posts),
        },
        "tools": {
            "total": len(task_posts),
            "by_tool": by_tool,
            "by_category": by_category,
            "error_count": error_count,
            "max_error_streak": max_error_streak,
            "recent_errors": recent_errors[-MAX_RECENT_ERRORS:],
        },
        "workspace_diff": ws_diff,
        "discrepancy_flags": discrepancy_flags,
    }
