"""Cold-start branching from deduplicated checkpoint snapshots with HANDOFF_CONTINUATION.md."""

from __future__ import annotations

from pathlib import Path
import shlex
import subprocess
from typing import Any, Optional
import uuid

from store import BridgeStore, utc_now


def _is_git_repo(path: Optional[str]) -> bool:
    if not path:
        return False
    p = Path(path)
    if not p.is_dir():
        return False
    res = subprocess.run(
        ["git", "-C", str(p), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return res.returncode == 0 and res.stdout.strip() == "true"


def _render_handoff(
    *,
    parent_meta: dict[str, Any],
    card: dict[str, Any],
    child_sid: str,
    guidance: str,
) -> str:
    ev = card.get("objective_evidence") or {}
    tools = ev.get("tools") or {}
    ws_diff = ev.get("workspace_diff") or {}
    flags = ev.get("discrepancy_flags") or []

    lines = [
        "# HANDOFF_CONTINUATION",
        "",
        "这是一次由 HumanLoop Bridge 从历史检查点发起的**冷启分支（Cold-Start Branch）**。",
        "工作区已精确还原至父会话指定卡片时刻的快照状态。",
        "",
        "## 分支谱系",
        f"- 父会话：`{parent_meta['session_id']}`（{parent_meta.get('title', '')}）",
        f"- 分叉检查点：`{card['card_id']}`（{card.get('title', '')}）",
        f"- 当前分支会话：`{child_sid}`",
        f"- 创建时间：{utc_now()}",
        "",
        "## 分叉点问题与原计划",
        f"- **声明状态**：`{card.get('claimed_outcome', 'in_progress')}`",
        f"- **当前问题**：{card.get('problem', '')}",
        f"- **原计划**：{card.get('plan', '')}",
    ]
    facts = card.get("verified_facts") or []
    if facts:
        lines += ["", "### 已核验事实"] + [f"- {item}" for item in facts]
    questions = card.get("open_questions") or []
    if questions:
        lines += ["", "### 待确认问题"] + [f"- {item}" for item in questions]

    lines += [
        "",
        "## 分叉点客观证据摘要",
        f"- 区间工具调用：{tools.get('total', 0)} 次，失败：{tools.get('error_count', 0)} 次",
        f"- 文件变更（basis={ws_diff.get('basis', 'unknown')}）：新增 {len(ws_diff.get('added') or [])} / 修改 {len(ws_diff.get('modified') or [])} / 删除 {len(ws_diff.get('deleted') or [])}",
    ]
    if flags:
        lines.append("- 静态偏差提示：")
        for f in flags:
            lines.append(f"  - `[{f.get('severity')}] {f.get('code')}`: {f.get('message')}")

    lines += [
        "",
        "## 操作员分支纠偏指导",
        guidance.strip() if guidance.strip() else "（无额外指导，请结合上述现状探索替代路线。）",
        "",
        "## 启动约定",
        "1. 首先调用 `hl_branch_context`（或阅读本文件）确认分支背景；",
        "2. 推进至阶段节点或准备做关键修改前，调用 `hl_checkpoint` 提交卡片并等待审阅。",
        "",
    ]
    return "\n".join(lines)


def create_branch(
    store: BridgeStore,
    parent_sid: str,
    checkpoint_id: str,
    *,
    guidance: str = "",
    title: Optional[str] = None,
    target_dir: Optional[str] = None,
    strategy: str = "copy",
) -> dict[str, Any]:
    """Create an isolated cold-start branch workspace from a checkpoint snapshot."""
    if strategy not in ("copy", "git_worktree"):
        raise ValueError(f"unsupported branch strategy: {strategy}")

    parent_meta = store.get_session(parent_sid)
    card = store.get_card(parent_sid, checkpoint_id)
    manifest = store.get_snapshot_manifest(parent_sid, checkpoint_id)
    if not manifest or not manifest.get("available"):
        raise ValueError(f"checkpoint {checkpoint_id} has no restorable workspace snapshot")

    branch_id = "br-" + uuid.uuid4().hex[:10]
    child_sid = "hl-" + uuid.uuid4().hex[:12]
    if target_dir:
        ws_dir = Path(target_dir).resolve()
    else:
        ws_dir = (store.branches_dir / branch_id / "workspace").resolve()

    if ws_dir.exists() and any(ws_dir.iterdir()):
        raise ValueError(f"branch target_dir is not empty: {ws_dir}")
    ws_dir.parent.mkdir(parents=True, exist_ok=True, mode=0o755)

    used_strategy = strategy
    if strategy == "git_worktree":
        parent_ws = parent_meta.get("workspace_dir")
        if not _is_git_repo(parent_ws):
            raise ValueError("git_worktree strategy requires parent workspace to be a git repository")
        res = subprocess.run(
            ["git", "-C", str(parent_ws), "worktree", "add", "--detach", str(ws_dir), "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode != 0:
            raise ValueError(f"git worktree add failed: {(res.stderr or res.stdout)[-400:]}")
        # Overlay exact checkpoint snapshot files so uncommitted checkpoint edits are faithfully restored
        restored_files = store.restore_snapshot(manifest, ws_dir)
    else:
        restored_files = store.restore_snapshot(manifest, ws_dir)

    handoff_text = _render_handoff(
        parent_meta=parent_meta,
        card=card,
        child_sid=child_sid,
        guidance=guidance,
    )
    handoff_path = ws_dir / "HANDOFF_CONTINUATION.md"
    handoff_path.write_text(handoff_text, encoding="utf-8")

    child_meta = store.create_session(
        session_id=child_sid,
        workspace_dir=str(ws_dir),
        title=title or f"{parent_meta.get('title', parent_sid)} @ {checkpoint_id}",
        agent_kind=parent_meta.get("agent_kind", "dsh"),
        mode=parent_meta.get("breakpoint", {}).get("mode", "card"),
        parent_session_id=parent_sid,
        parent_checkpoint_id=checkpoint_id,
        branch_guidance=guidance,
    )

    store.append_event(
        parent_sid,
        "branch_created",
        {
            "checkpoint_id": checkpoint_id,
            "child_session_id": child_sid,
            "branch_id": branch_id,
            "workspace_dir": str(ws_dir),
            "strategy": used_strategy,
        },
    )
    store.append_event(
        child_sid,
        "branch_initialized",
        {
            "parent_session_id": parent_sid,
            "parent_checkpoint_id": checkpoint_id,
            "branch_id": branch_id,
            "restored_files": restored_files,
            "strategy": used_strategy,
        },
    )

    q_ws = shlex.quote(str(ws_dir))
    headless_cmd = (
        f"cd {q_ws} && HLB_SESSION_ID={shlex.quote(child_sid)} "
        f'dsh --profile headless "先阅读 HANDOFF_CONTINUATION.md 并调用 hl_branch_context，然后继续任务。"'
    )
    interactive_cmd = f"cd {q_ws} && HLB_SESSION_ID={shlex.quote(child_sid)} dsh"

    return {
        "branch_id": branch_id,
        "session_id": child_sid,
        "parent_session_id": parent_sid,
        "parent_checkpoint_id": checkpoint_id,
        "strategy": used_strategy,
        "workspace_dir": str(ws_dir),
        "handoff_path": str(handoff_path),
        "restored_files": restored_files,
        "commands": {
            "dsh_headless": headless_cmd,
            "dsh_interactive": interactive_cmd,
        },
        "session": child_meta,
    }
