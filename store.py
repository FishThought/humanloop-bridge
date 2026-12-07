"""Core persistence, session routing, content-addressed snapshots, and breakpoint state machine."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Callable, Optional
import uuid
import stat
from checkpoint_freeze import serialized_checkpoint, outstanding_writers, freeze_context, digest, read_frozen_context

SCHEMA_VERSION = "humanloop-bridge-1"
DEFAULT_SKIP_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".runtime",
    ".humanloop",
    "target",
    "dist",
    "build",
    ".next",
    ".cache",
})
DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024

HUMANLOOP_TOOL_SUFFIXES = frozenset({
    "hl_architecture",
    "hl_plan",
    "hl_progress",
    "hl_guidance_ack",
    "hl_attach",
    "hl_checkpoint",
    "hl_wait_decision",
    "hl_branch_context",
})

READONLY_TOOLS = frozenset({
    "read",
    "read_file",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "glob",
    "grep",
    "grep_search",
    "find",
    "find_by_name",
    "ls",
    "list_dir",
    "search",
    "web_search",
    "search_web",
    "web_fetch",
    "todoread",
    "todowrite",
    "todo_write",
    "list_resources",
    "list_mcp_resources",
    "read_resource",
    "job_list",
    "job_output",
    "working_directory",
    "get_goal",
    "present",
    "skill",
})

EXEC_TOOLS = frozenset({
    "bash",
    "shell",
    "exec",
    "run_command",
    "terminal",
    "command",
    "sh",
    "zsh",
    "python",
    "pwsh",
    "powershell",
    "cmd",
    "cmd.exe",
})

WRITE_TOOLS = frozenset({
    "write",
    "write_file",
    "edit",
    "edit_file",
    "multi_edit",
    "multiedit",
    "apply_patch",
    "patch",
    "create_file",
    "delete_file",
    "notebook_edit",
    "notebookedit",
    "replace_file_content",
    "multi_replace_file_content",
})

VALID_BREAKPOINT_MODES = frozenset({"off", "card", "auto_step"})
VALID_DECISION_ACTIONS = frozenset({"continue", "guide", "abort"})
VALID_CLAIMED_OUTCOMES = frozenset({"in_progress", "milestone_passed", "blocked", "completed"})


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def normalize_tool_name(name: Any) -> str:
    raw = str(name or "").strip().lower()
    return raw


def bare_tool_name(name: Any) -> str:
    low = normalize_tool_name(name)
    if not low:
        return ""
    # Split on common MCP/plugin delimiters: mcp__server__tool, server:tool, server.tool, server/tool
    for sep in ("__", ":", "/", "."):
        if sep in low:
            low = low.rsplit(sep, 1)[-1]
    return low


def is_humanloop_tool(name: Any, extra_prefixes: tuple[str, ...] = ()) -> bool:
    low = normalize_tool_name(name)
    if not low:
        return False
    bare = bare_tool_name(low)
    if bare in HUMANLOOP_TOOL_SUFFIXES:
        return True
    prefixes = ("mcp__humanloop__", "humanloop__", "humanloop:") + tuple(
        p.strip().lower() for p in extra_prefixes if p and p.strip()
    )
    return any(low.startswith(p) for p in prefixes)


def classify_tool(name: Any, extra_prefixes: tuple[str, ...] = ()) -> str:
    if is_humanloop_tool(name, extra_prefixes):
        return "humanloop"
    bare = bare_tool_name(name)
    if bare in READONLY_TOOLS:
        return "readonly"
    if bare in EXEC_TOOLS:
        return "exec"
    if bare in WRITE_TOOLS:
        return "write"
    return "other"


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        max_attempts = 8 if os.name == "nt" else 1
        for attempt in range(max_attempts):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt + 1 >= max_attempts:
                    raise
                time.sleep(0.01 * (attempt + 1))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_json(path: Path, value: Any, mode: int = 0o600) -> None:
    raw = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    _atomic_write_bytes(path, raw, mode=mode)


def _extract_command_or_target(tool_name: str, tool_input: Any) -> str:
    if not isinstance(tool_input, dict):
        return str(tool_input or "")[:200]
    for key in ("command", "cmd", "CommandLine", "file_path", "path", "Path", "target", "pattern", "query"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:240]
    return ""


def _parse_tool_outcome(tool_response: Any) -> tuple[bool, Optional[int], str]:
    """Infer failure boolean, exit_code (if any), and concise excerpt from heterogeneous hook payloads."""
    if tool_response is None:
        return False, None, ""
    if isinstance(tool_response, str):
        text = tool_response
        exit_code = _infer_exit_code_from_text(text)
        failed = (exit_code is not None and exit_code != 0) or bool(
            re.search(r"\b(traceback \(most recent call last\)|fatal:|command failed)\b", text, re.I)
        )
        return failed, exit_code, text[:500]
    if isinstance(tool_response, dict):
        exit_code = None
        for key in ("exit_code", "exitCode", "returncode", "return_code", "code"):
            val = tool_response.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                exit_code = val
                break
        is_error = bool(
            tool_response.get("is_error")
            or tool_response.get("isError")
            or tool_response.get("error")
            or tool_response.get("failed")
            or tool_response.get("success") is False
            or tool_response.get("ok") is False
        )
        parts = []
        for key in ("stderr", "error", "stdout", "output", "content", "message", "text"):
            val = tool_response.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
            elif isinstance(val, list):
                joined = "\n".join(
                    str(item.get("text", item)) if isinstance(item, dict) else str(item)
                    for item in val[:6]
                ).strip()
                if joined:
                    parts.append(joined)
        excerpt = "\n".join(parts)[:500]
        if exit_code is None and excerpt:
            exit_code = _infer_exit_code_from_text(excerpt)
        failed = is_error or (exit_code is not None and exit_code != 0)
        return failed, exit_code, excerpt
    return False, None, str(tool_response)[:500]


def _infer_exit_code_from_text(text: str) -> Optional[int]:
    m = re.search(r"(?:exit[_\s]?code|exited with code|return[_\s]?code)\s*[:=]?\s*(-?\d+)", text, re.I)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


class BridgeStore:
    """Thread-safe store for HumanLoop Bridge sessions, events, cards, and deduplicated blobs."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        extra_humanloop_prefixes: tuple[str, ...] = (),
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    ) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.sessions_dir = self.data_dir / "sessions"
        self.blobs_dir = self.data_dir / "blobs"
        self.branches_dir = self.data_dir / "branches"
        self.auth_token_path = self.data_dir / "auth.token"
        self.extra_humanloop_prefixes = tuple(extra_humanloop_prefixes)
        self.max_file_bytes = max_file_bytes
        self.lock = threading.RLock()
        from planning import Planning
        self.planning = Planning(self)
        self._waiters: dict[tuple[str, str], threading.Event] = {}
        self._active_waiters: dict[tuple[str, str], int] = {}
        self._mcp_session_bindings: dict[str, str] = {}

        for directory in (self.data_dir, self.sessions_dir, self.blobs_dir, self.branches_dir):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        from task_runtime import TaskRuntime
        self.tasks = TaskRuntime(self)

    # ---------- Auth Token ----------

    def ensure_auth_token(self, explicit_token: Optional[str] = None) -> str:
        if explicit_token:
            return explicit_token
        with self.lock:
            if self.auth_token_path.is_file():
                token = self.auth_token_path.read_text(encoding="utf-8").strip()
                if token:
                    return token
            token = secrets.token_urlsafe(32)
            _atomic_write_bytes(self.auth_token_path, (token + "\n").encode("utf-8"), mode=0o600)
            return token

    # ---------- Content-Addressed Blobs & Snapshots ----------

    def _blob_path(self, sha256_hex: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", sha256_hex):
            raise ValueError(f"invalid sha256 digest: {sha256_hex}")
        return self.blobs_dir / sha256_hex[:2] / sha256_hex

    def put_blob(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        dest = self._blob_path(digest)
        if not dest.is_file():
            _atomic_write_bytes(dest, data, mode=0o600)
        return digest

    def read_blob(self, sha256_hex: str) -> bytes:
        return self._blob_path(sha256_hex).read_bytes()

    def capture_workspace_snapshot(self, workspace_dir: Optional[str | Path], relative_paths=None, persist_blobs=True) -> dict[str, Any]:
        """Two full content passes detect changes in the declared snapshot scope.

        This is not a filesystem transaction or proof of external writer quiescence.
        """
        first = self._capture_workspace_pass(workspace_dir, relative_paths, persist_blobs) if relative_paths is not None else self._capture_workspace_pass(workspace_dir)
        second = self._capture_workspace_pass(workspace_dir, relative_paths, persist_blobs) if relative_paths is not None else self._capture_workspace_pass(workspace_dir)
        matched = (first.get('files') == second.get('files') and
                   first.get('skipped') == second.get('skipped'))
        excluded_reasons = {'excluded_dir', 'symlink', 'symlink_dir', 'outside_workspace', 'reparse_file'}
        unexpected = [x for x in first.get('skipped', []) if x['reason'] not in excluded_reasons]
        issues = list(unexpected)
        if not matched:
            issues.append(dict(path='', reason='workspace_changed_during_capture'))
        first['schema'] = 'snapshot-manifest-2'
        first['quality'] = dict(capture_available=first['available'],
            declared_scope_complete=first['available'] and not unexpected,
            capture_consistency='matched_two_passes' if matched and first['available'] else 'changed_or_unavailable',
            restore_verified=False, external_writers_quiescent=False, issues=issues,
            excluded=[x for x in first.get('skipped', []) if x['reason'] in excluded_reasons],
            declared_scope='regular in-workspace files within max_file_bytes; configured directories and links excluded',
            max_file_bytes=self.max_file_bytes)
        return first

    def _capture_workspace_pass(self, workspace_dir: Optional[str | Path], relative_paths=None, persist_blobs=True) -> dict[str, Any]:
        """Walk workspace safely (no symlinks, containment check) and store unique files in blob pool.

        Callers coordinating a checkpoint hold the admission lock across passes.
        """
        if not workspace_dir:
            return {
                "schema": "snapshot-manifest-1",
                "available": False,
                "reason": "no_workspace_dir",
                "workspace_dir": None,
                "captured_at": utc_now(),
                "file_count": 0,
                "files": {},
                "skipped": [],
            }
        root_path = Path(workspace_dir)
        if not root_path.is_dir():
            return {
                "schema": "snapshot-manifest-1",
                "available": False,
                "reason": "workspace_not_found",
                "workspace_dir": str(root_path),
                "captured_at": utc_now(),
                "file_count": 0,
                "files": {},
                "skipped": [],
            }
        root = root_path.resolve()
        root_str = str(root)
        files: dict[str, dict[str, Any]] = {}
        skipped: list[dict[str, Any]] = []

        if relative_paths is not None:
            from contracts import safe_path
            if not isinstance(relative_paths,list) or len(relative_paths)>32:
                raise ValueError('verification_scope_limit')
            total=0
            for relative in relative_paths:
                actual=safe_path(root_str,relative)
                try:
                    st=os.lstat(actual)
                    if not stat.S_ISREG(st.st_mode) or st.st_size>self.max_file_bytes or total+st.st_size>16*1024*1024:
                        raise ValueError('verification_scope_size_or_type')
                    flags=os.O_RDONLY|getattr(os,'O_BINARY',0)|getattr(os,'O_NOFOLLOW',0)
                    with os.fdopen(os.open(actual,flags),'rb') as stream:
                        opened=os.fstat(stream.fileno())
                        data=stream.read(min(self.max_file_bytes,16*1024*1024-total)+1)
                    after=os.lstat(actual)
                    if ((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns)
                        or (st.st_dev,st.st_ino)!=(opened.st_dev,opened.st_ino) or len(data)!=st.st_size):
                        raise ValueError('verification_file_changed_during_read')
                    total+=len(data)
                    files[relative]={'sha256':self.put_blob(data) if persist_blobs else hashlib.sha256(data).hexdigest(),'size':len(data),'mode':st.st_mode&0o777}
                except (OSError,ValueError):
                    skipped.append({'path':relative,'reason':'verification_scope_unavailable'})
            return dict(available=True,files=files,skipped=skipped,workspace_dir=root_str,captured_at=utc_now())

        def walk_error(exc):
            skipped.append({'path': os.path.relpath(exc.filename or root_str, root_str),
                            'reason': 'walk_error:%s' % exc.errno})

        for current_root, dirnames, filenames in os.walk(root_str, topdown=True, followlinks=False, onerror=walk_error):
            kept_dirs = []
            for dname in sorted(dirnames):
                full_dir = os.path.join(current_root, dname)
                rel_dir = os.path.relpath(full_dir, root_str).replace("\\", "/")
                if dname in DEFAULT_SKIP_DIRS:
                    skipped.append({"path": rel_dir, "reason": "excluded_dir"})
                    continue
                try:
                    is_link = os.path.islink(full_dir) or (getattr(os.lstat(full_dir), 'st_file_attributes', 0) & 0x400)
                except OSError as exc:
                    skipped.append({'path': rel_dir, 'reason': 'stat_error:%s' % exc.errno})
                    continue
                if is_link:
                    skipped.append({"path": rel_dir, "reason": "symlink_dir"})
                    continue
                real_dir = os.path.realpath(full_dir)
                if os.path.commonpath([root_str, real_dir]) != root_str:
                    skipped.append({"path": rel_dir, "reason": "outside_workspace"})
                    continue
                kept_dirs.append(dname)
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                full_file = os.path.join(current_root, fname)
                rel_file = os.path.relpath(full_file, root_str).replace("\\", "/")
                if os.path.islink(full_file):
                    skipped.append({"path": rel_file, "reason": "symlink"})
                    continue
                real_file = os.path.realpath(full_file)
                if os.path.commonpath([root_str, real_file]) != root_str:
                    skipped.append({"path": rel_file, "reason": "outside_workspace"})
                    continue
                try:
                    st = os.lstat(full_file)
                except OSError as exc:
                    skipped.append({"path": rel_file, "reason": f"stat_error:{exc.errno}"})
                    continue
                if getattr(st, 'st_file_attributes', 0) & 0x400:
                    skipped.append({'path': rel_file, 'reason': 'reparse_file'})
                    continue
                if not stat.S_ISREG(st.st_mode):
                    skipped.append({'path': rel_file, 'reason': 'not_regular_file'})
                    continue
                if st.st_size > self.max_file_bytes:
                    skipped.append({"path": rel_file, "reason": "too_large", "size": st.st_size})
                    continue
                try:
                    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
                    with os.fdopen(os.open(full_file, flags), 'rb') as fh:
                        opened = os.fstat(fh.fileno())
                        if (st.st_dev, st.st_ino) != (opened.st_dev, opened.st_ino) or not stat.S_ISREG(opened.st_mode):
                            skipped.append({'path': rel_file, 'reason': 'file_replaced_during_read'})
                            continue
                        data = fh.read(self.max_file_bytes + 1)
                    after = os.lstat(full_file)
                    if ((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) !=
                            (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                            or len(data) != st.st_size):
                        skipped.append({'path': rel_file, 'reason': 'file_changed_during_read'})
                        continue
                except OSError as exc:
                    skipped.append({"path": rel_file, "reason": f"read_error:{exc.errno}"})
                    continue
                digest = self.put_blob(data)
                files[rel_file] = {
                    "sha256": digest,
                    "size": len(data),
                    "mode": st.st_mode & 0o777,
                }

        return {
            "schema": "snapshot-manifest-1",
            "available": True,
            "workspace_dir": root_str,
            "captured_at": utc_now(),
            "file_count": len(files),
            "files": files,
            "skipped": skipped,
        }

    def restore_snapshot(self, manifest: dict[str, Any], target_dir: Path | str) -> int:
        """Materialize a snapshot manifest from the blob pool into target_dir."""
        target = Path(target_dir).resolve()
        target.mkdir(parents=True, exist_ok=True, mode=0o755)
        target_str = str(target)
        restored = 0
        for rel, entry in (manifest.get("files") or {}).items():
            clean_rel = Path(rel)
            if clean_rel.is_absolute() or ".." in clean_rel.parts:
                raise ValueError(f"unsafe snapshot path: {rel}")
            dest = (target / clean_rel).resolve()
            if os.path.commonpath([target_str, str(dest)]) != target_str:
                raise ValueError(f"snapshot path escapes target: {rel}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = self.read_blob(entry["sha256"])
            dest.write_bytes(data)
            mode = int(entry.get("mode", 0o644)) & 0o755
            if mode & 0o100:
                try:
                    os.chmod(dest, mode | 0o600)
                except OSError:
                    pass
            restored += 1
        return restored

    # ---------- Session Paths & Persistence ----------

    def _session_dir(self, sid: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", sid):
            raise ValueError(f"invalid session id: {sid}")
        return self.sessions_dir / sid

    def _meta_path(self, sid: str) -> Path:
        return self._session_dir(sid) / "meta.json"

    def _events_path(self, sid: str) -> Path:
        return self._session_dir(sid) / "events.jsonl"

    def _cards_dir(self, sid: str) -> Path:
        return self._session_dir(sid) / "cards"

    def _snapshots_dir(self, sid: str) -> Path:
        return self._session_dir(sid) / "snapshots"

    def _save_meta_locked(self, meta: dict[str, Any]) -> None:
        meta["updated_at"] = utc_now()
        tasks = getattr(self, 'tasks', None)
        if tasks and tasks.row('tasks', meta['session_id']):
            with tasks.tx():
                tasks.save_projection(meta)
                projection = dict(meta)
                for field in ('workflow', 'task', 'task_id', 'host_key', 'lifecycle'):
                    projection.pop(field, None)
                projection['external_session_id'] = None
                atomic_write_json(self._meta_path(meta['session_id']), projection)
        else:
            atomic_write_json(self._meta_path(meta['session_id']), meta)

    def get_session(self, sid: str) -> dict[str, Any]:
        with self.lock:
            path = self._meta_path(sid)
            if not path.is_file():
                raise KeyError(f"session not found: {sid}")
            meta = json.loads(path.read_text(encoding="utf-8"))
            if meta.get('construction_pending') and hasattr(self, 'tasks'):
                meta['construction_pending'] = not bool(self.tasks.row('tasks', sid))
            return self.tasks.project(meta) if hasattr(self, 'tasks') else meta

    def list_sessions(self) -> list[dict[str, Any]]:
        with self.lock:
            items: list[dict[str, Any]] = []
            if not self.sessions_dir.is_dir():
                return items
            for child in sorted(self.sessions_dir.iterdir()):
                meta_file = child / "meta.json"
                if meta_file.is_file():
                    try:
                        entry = self.get_session(child.name)
                        if not entry.get('construction_pending'): items.append(entry)
                    except (ValueError, OSError):
                        continue
            items.sort(key=lambda s: s.get("updated_at", ""), reverse=True)
            return items

    def create_session(
        self,
        *,
        workspace_dir: Optional[str] = None,
        title: Optional[str] = None,
        agent_kind: str = "dsh",
        external_session_id: Optional[str] = None,
        mode: str = "card",
        parent_session_id: Optional[str] = None,
        parent_checkpoint_id: Optional[str] = None,
        branch_guidance: str = "",
        session_id: Optional[str] = None,
        _construction_request_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if mode not in VALID_BREAKPOINT_MODES:
            raise ValueError(f"invalid breakpoint mode: {mode}")
        sid = session_id or ("hl-" + uuid.uuid4().hex[:12])
        canonical_ws = str(Path(workspace_dir).resolve()) if workspace_dir else None
        now = utc_now()
        meta: dict[str, Any] = {
            "schema": SCHEMA_VERSION,
            "session_id": sid,
            "title": title or (Path(canonical_ws).name if canonical_ws else sid),
            "agent_kind": agent_kind or "dsh",
            "workspace_dir": canonical_ws,
            "external_session_id": external_session_id or None,
            "transcript_path": None,
            "created_at": now,
            "updated_at": now,
            "next_seq": 1,
            "card_count": 0,
            "last_card_id": None,
            "last_card_seq": 0,
            "parent_session_id": parent_session_id,
            "parent_checkpoint_id": parent_checkpoint_id,
            "branch_guidance": branch_guidance,
            "construction_pending": bool(_construction_request_id),
            "continuation_request_id": _construction_request_id,
            "dsh_log_sync": {
                "path": None,
                "size": 0,
                "mtime_ns": 0,
                "imported_lines": 0,
                "imported_events": 0,
                "reset_count": 0,
            },
            "breakpoint": {
                "mode": mode,
                "max_ops_without_card": 15,
                "max_consecutive_errors": 3,
                "max_empty_waits": 3,
                "manual_pause_requested": False,
                "status": "running",
                "active_checkpoint_id": None,
                "ops_since_card": 0,
                "readonly_ops_since_card": 0,
                "consecutive_errors": 0,
                "empty_waits": 0,
                "pause_reason": None,
            },
        }
        with self.lock:
            if external_session_id and any(m.get("external_session_id") == external_session_id and m.get("workflow") and not self._is_task_session(m) for m in self.list_sessions()):
                raise ValueError("external session already has a managed binding")
            sdir = self._session_dir(sid)
            sdir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._cards_dir(sid).mkdir(parents=True, exist_ok=True, mode=0o700)
            self._snapshots_dir(sid).mkdir(parents=True, exist_ok=True, mode=0o700)
            self._save_meta_locked(meta)
        return meta

    def bind_mcp_session(self, mcp_session_id: Optional[str], sid: str) -> None:
        if mcp_session_id:
            with self.lock:
                self._mcp_session_bindings[mcp_session_id] = sid

    def _is_task_session(self, meta: dict[str, Any]) -> bool:
        # JSON is a compatibility projection and deliberately omits task_id.
        return bool(meta.get('task_id') or self.tasks.is_task(meta['session_id']))

    def _can_adopt_session(self, meta: dict[str, Any]) -> bool:
        bp = meta.get('breakpoint', {})
        return (not self._is_task_session(meta) and bp.get('status') == 'running'
                and not bp.get('manual_pause_requested') and not bp.get('active_checkpoint_id'))

    def resolve_or_create_session(
        self,
        *,
        session_id: Optional[str] = None,
        external_session_id: Optional[str] = None,
        workspace_dir: Optional[str] = None,
        mcp_session_id: Optional[str] = None,
        title: Optional[str] = None,
        agent_kind: str = "dsh",
        transcript_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Resolve session with anti-collision rules for concurrent processes in the same cwd."""
        canonical_ws = str(Path(workspace_dir).resolve()) if workspace_dir else None
        ext_id = (external_session_id or "").strip() or None

        with self.lock:
            if ext_id:
                owner = next((m for m in self.list_sessions() if m.get("external_session_id") == ext_id and m.get("workflow") and not self._is_task_session(m)), None)
                if owner:
                    if session_id and session_id != owner["session_id"]:
                        raise ValueError("cannot replace a managed external-session binding")
                    if mcp_session_id:
                        self._mcp_session_bindings[mcp_session_id] = owner["session_id"]
                    return owner
            # 1. Explicit HumanLoop session_id
            if session_id:
                try:
                    meta = self.get_session(session_id)
                except KeyError:
                    meta = self.create_session(
                        session_id=session_id,
                        workspace_dir=canonical_ws,
                        title=title,
                        agent_kind=agent_kind,
                        external_session_id=ext_id,
                    )
                else:
                    if self._is_task_session(meta):
                        if ext_id and ext_id != meta.get('external_session_id'):
                            raise ValueError('task belongs to another host')
                        if mcp_session_id: self._mcp_session_bindings[mcp_session_id] = meta['session_id']
                        return meta
                    changed = False
                    if ext_id and not meta.get("external_session_id"):
                        meta["external_session_id"] = ext_id
                        changed = True
                    if canonical_ws and not meta.get("workspace_dir"):
                        meta["workspace_dir"] = canonical_ws
                        changed = True
                    if transcript_path and meta.get("transcript_path") != transcript_path:
                        meta["transcript_path"] = transcript_path
                        changed = True
                    if changed:
                        self._save_meta_locked(meta)
                if mcp_session_id:
                    self._mcp_session_bindings[mcp_session_id] = meta["session_id"]
                return meta

            all_sessions = [m for m in self.list_sessions() if not self._is_task_session(m)]

            # 2. Exact match on external_session_id
            if ext_id:
                for meta in all_sessions:
                    if meta.get("external_session_id") == ext_id:
                        changed = False
                        if canonical_ws and not meta.get("workspace_dir"):
                            meta["workspace_dir"] = canonical_ws
                            changed = True
                        if transcript_path and meta.get("transcript_path") != transcript_path:
                            meta["transcript_path"] = transcript_path
                            changed = True
                        if changed:
                            self._save_meta_locked(meta)
                        if mcp_session_id:
                            self._mcp_session_bindings[mcp_session_id] = meta["session_id"]
                        return meta

                # Anti-collision rule: if ext_id is new, ONLY adopt an active session on same cwd
                # that does NOT yet have a different external_session_id.
                if canonical_ws:
                    for meta in all_sessions:
                        if (
                            meta.get("workspace_dir") == canonical_ws
                            and self._can_adopt_session(meta)
                            and not meta.get("external_session_id")
                        ):
                            meta["external_session_id"] = ext_id
                            if transcript_path:
                                meta["transcript_path"] = transcript_path
                            self._save_meta_locked(meta)
                            if mcp_session_id:
                                self._mcp_session_bindings[mcp_session_id] = meta["session_id"]
                            return meta

                # Otherwise spawn a brand-new independent session (prevents dual-dsh collision)
                created = self.create_session(
                    workspace_dir=canonical_ws,
                    title=title,
                    agent_kind=agent_kind,
                    external_session_id=ext_id,
                )
                if transcript_path:
                    created["transcript_path"] = transcript_path
                    self._save_meta_locked(created)
                if mcp_session_id:
                    self._mcp_session_bindings[mcp_session_id] = created["session_id"]
                return created

            # 3. MCP session binding (when no explicit session_id or external_session_id)
            if mcp_session_id and mcp_session_id in self._mcp_session_bindings:
                bound_sid = self._mcp_session_bindings[mcp_session_id]
                try:
                    meta = self.get_session(bound_sid)
                    is_empty_placeholder = (
                        not meta.get("workspace_dir")
                        and not meta.get("external_session_id")
                        and int(meta.get("card_count", 0)) == 0
                        and int(meta.get("next_seq", 1)) <= 1
                    )
                    if is_empty_placeholder and canonical_ws:
                        # Prefer an already-active session on this workspace (e.g. created by dsh tools/pre-execute)
                        for existing in all_sessions:
                            if (
                                existing["session_id"] != bound_sid
                                and existing.get("workspace_dir") == canonical_ws
                                and self._can_adopt_session(existing)
                            ):
                                self._mcp_session_bindings[mcp_session_id] = existing["session_id"]
                                return existing
                    if not canonical_ws or not meta.get("workspace_dir") or meta.get("workspace_dir") == canonical_ws:
                        if canonical_ws and not meta.get("workspace_dir"):
                            meta["workspace_dir"] = canonical_ws
                            self._save_meta_locked(meta)
                        return meta
                except KeyError:
                    pass

            # 4. Active session bound to canonical workspace_dir
            if canonical_ws:
                for meta in all_sessions:
                    if (
                        meta.get("workspace_dir") == canonical_ws
                        and self._can_adopt_session(meta)
                    ):
                        if mcp_session_id:
                            self._mcp_session_bindings[mcp_session_id] = meta["session_id"]
                        return meta

            # 5. Create new session
            created = self.create_session(
                workspace_dir=canonical_ws,
                title=title,
                agent_kind=agent_kind,
                external_session_id=None,
            )
            if mcp_session_id:
                self._mcp_session_bindings[mcp_session_id] = created["session_id"]
            return created

    # ---------- Events ----------

    def append_event(self, sid: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.append_events(sid, [(event_type, payload)])[0]

    def append_events(
        self,
        sid: str,
        items: list[tuple[str, dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        if not items:
            return []
        with self.lock:
            meta = self.get_session(sid)
            seq = int(meta.get("next_seq", 1))
            now = utc_now()
            created: list[dict[str, Any]] = []
            lines: list[str] = []
            for event_type, payload in items:
                event = {
                    "event_id": f"ev-{seq:06d}",
                    "seq": seq,
                    "ts": now,
                    "type": event_type,
                    "payload": payload,
                }
                created.append(event)
                lines.append(json.dumps(event, ensure_ascii=False) + "\n")
                seq += 1
            ev_path = self._events_path(sid)
            with ev_path.open("a", encoding="utf-8") as fh:
                fh.writelines(lines)
                fh.flush()
            meta["next_seq"] = seq
            self._save_meta_locked(meta)
            return created

    def read_events(
        self,
        sid: str,
        *,
        after_seq: int = 0,
        upto_seq: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        ev_path = self._events_path(sid)
        if not ev_path.is_file():
            return []
        results: list[dict[str, Any]] = []
        with ev_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                seq = int(ev.get("seq", 0))
                if seq <= after_seq:
                    continue
                if upto_seq is not None and seq > upto_seq:
                    continue
                results.append(ev)
        return results

    # ---------- Cards & Snapshots ----------

    def list_cards(self, sid: str) -> list[dict[str, Any]]:
        cdir = self._cards_dir(sid)
        if not cdir.is_dir():
            return []
        cards: list[dict[str, Any]] = []
        for path in sorted(cdir.glob("*.json")):
            try:
                cards.append(json.loads(path.read_text(encoding="utf-8")))
            except (ValueError, OSError):
                continue
        cards.sort(key=lambda c: int(c.get("index", 0)))
        return cards

    def get_card(self, sid: str, card_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,32}", card_id):
            raise ValueError(f"invalid card_id: {card_id}")
        path = self._cards_dir(sid) / f"{card_id}.json"
        if not path.is_file():
            raise KeyError(f"card not found: {sid}/{card_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def get_snapshot_manifest(self, sid: str, card_id: Optional[str]) -> Optional[dict[str, Any]]:
        if not card_id:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,32}", card_id):
            return None
        path = self._snapshots_dir(sid) / card_id / "manifest.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    # ---------- Hook Operations ----------

    def handle_pre_tool(
        self,
        *,
        tool_name: str,
        tool_input: Any = None,
        session_id: Optional[str] = None,
        external_session_id: Optional[str] = None,
        workspace_dir: Optional[str] = None,
        transcript_path: Optional[str] = None,
    ) -> dict[str, Any]:
        meta = self.resolve_or_create_session(
            session_id=session_id,
            external_session_id=external_session_id,
            workspace_dir=workspace_dir,
            transcript_path=transcript_path,
        )
        sid = meta["session_id"]
        norm_name = normalize_tool_name(tool_name)
        category = classify_tool(norm_name, self.extra_humanloop_prefixes)
        target = _extract_command_or_target(norm_name, tool_input)

        with self.lock:
            meta = self.get_session(sid)
            bp = meta["breakpoint"]
            allow = True
            reason = ""
            workflow_gate = ((False, 'continuation construction is not registered; retry its build operation')
                             if meta.get('construction_pending') else
                             self.planning.gate(sid, bare_tool_name(norm_name), category))
            if workflow_gate is not None:
                allow, reason = workflow_gate
            elif category != "humanloop":
                if bp.get("status") == "paused":
                    allow = False
                    cid = bp.get("active_checkpoint_id") or "current"
                    reason = (
                        f"HumanLoop 断点审批中 (session_id='{sid}', checkpoint='{cid}')。"
                        f"请调用 hl_wait_decision(session_id='{sid}', checkpoint_id='{cid}') 等待操作员放行，放行前禁止执行其他工具。"
                    )
                elif bp.get("status") == "must_checkpoint" or bp.get("manual_pause_requested"):
                    bp["status"] = "must_checkpoint"
                    why = bp.get("pause_reason") or "操作员请求手动下断点"
                    self._save_meta_locked(meta)
                    allow = False
                    reason = (
                        f"HumanLoop 已触发断点（session_id='{sid}'，原因：{why}）。"
                        f"请立即调用 hl_checkpoint(session_id='{sid}', ...) 提交当前进展、客观结果与下一步计划。"
                    )

        self.append_event(
            sid,
            "hook_pre",
            {
                "tool_name": norm_name,
                "bare_tool": bare_tool_name(norm_name),
                "category": category,
                "target": target,
                "decision": "allow" if allow else "block",
                "reason": reason,
            },
        )
        return {
            "session_id": sid,
            "decision": "allow" if allow else "block",
            "allow": allow,
            "reason": reason,
            "status": bp.get("status"),
            "workflow": self.planning.context(sid),
        }

    def handle_post_tool(
        self,
        *,
        tool_name: str,
        tool_input: Any = None,
        tool_response: Any = None,
        session_id: Optional[str] = None,
        external_session_id: Optional[str] = None,
        workspace_dir: Optional[str] = None,
        transcript_path: Optional[str] = None,
    ) -> dict[str, Any]:
        meta = self.resolve_or_create_session(
            session_id=session_id,
            external_session_id=external_session_id,
            workspace_dir=workspace_dir,
            transcript_path=transcript_path,
        )
        sid = meta["session_id"]
        norm_name = normalize_tool_name(tool_name)
        category = classify_tool(norm_name, self.extra_humanloop_prefixes)
        target = _extract_command_or_target(norm_name, tool_input)
        failed, exit_code, excerpt = _parse_tool_outcome(tool_response)

        ev = self.append_event(
            sid,
            "hook_post",
            {
                "tool_name": norm_name,
                "bare_tool": bare_tool_name(norm_name),
                "category": category,
                "target": target,
                "failed": failed,
                "exit_code": exit_code,
                "excerpt": excerpt,
            },
        )

        with self.lock:
            meta = self.get_session(sid)
            bp = meta["breakpoint"]
            if category != "humanloop":
                if category == "readonly":
                    bp["readonly_ops_since_card"] = int(bp.get("readonly_ops_since_card", 0)) + 1
                else:
                    # Only mutating/exec/action tools count toward auto_step op budget
                    bp["ops_since_card"] = int(bp.get("ops_since_card", 0)) + 1
                if failed:
                    bp["consecutive_errors"] = int(bp.get("consecutive_errors", 0)) + 1
                else:
                    bp["consecutive_errors"] = 0

                if bp.get("mode") == "auto_step" and bp.get("status") == "running":
                    max_ops = int(bp.get("max_ops_without_card", 15))
                    max_err = int(bp.get("max_consecutive_errors", 3))
                    if bp["ops_since_card"] >= max_ops:
                        bp["status"] = "must_checkpoint"
                        bp["pause_reason"] = f"距上次打卡已执行 {bp['ops_since_card']} 次写/执行类工具（阈值 {max_ops}）"
                    elif bp["consecutive_errors"] >= max_err:
                        bp["status"] = "must_checkpoint"
                        bp["pause_reason"] = f"连续 {bp['consecutive_errors']} 次工具执行失败（阈值 {max_err}）"
                self._save_meta_locked(meta)

        return {
            "session_id": sid,
            "event_id": ev["event_id"],
            "seq": ev["seq"],
            "category": category,
            "failed": failed,
            "breakpoint": bp,
        }

    def handle_stop(
        self,
        *,
        session_id: Optional[str] = None,
        external_session_id: Optional[str] = None,
        workspace_dir: Optional[str] = None,
        transcript_path: Optional[str] = None,
        reason: str = "turn_stop",
    ) -> dict[str, Any]:
        meta = self.resolve_or_create_session(
            session_id=session_id,
            external_session_id=external_session_id,
            workspace_dir=workspace_dir,
            transcript_path=transcript_path,
        )
        sid = meta["session_id"]
        ev = self.append_event(sid, "hook_stop", {"reason": reason})
        return {"session_id": sid, "event_id": ev["event_id"], "seq": ev["seq"]}

    # ---------- Control Operations ----------

    def request_manual_pause(self, sid: str, reason: str = "操作员手动下断点") -> dict[str, Any]:
        with self.lock:
            meta = self.get_session(sid)
            bp = meta["breakpoint"]
            bp["manual_pause_requested"] = True
            bp["pause_reason"] = reason
            if bp.get("status") == "running":
                bp["status"] = "must_checkpoint"
            self._save_meta_locked(meta)
        self.append_event(sid, "manual_pause_requested", {"reason": reason})
        return self.get_session(sid)

    def update_mode(
        self,
        sid: str,
        *,
        mode: Optional[str] = None,
        max_ops_without_card: Optional[int] = None,
        max_consecutive_errors: Optional[int] = None,
        max_empty_waits: Optional[int] = None,
    ) -> dict[str, Any]:
        with self.lock:
            meta = self.get_session(sid)
            bp = meta["breakpoint"]
            if mode is not None:
                if mode not in VALID_BREAKPOINT_MODES:
                    raise ValueError(f"invalid breakpoint mode: {mode}")
                if mode == 'off' and self.tasks.is_task(sid):
                    task=self.tasks.task(sid)
                    if task['lifecycle'] in ('open','draft'):raise ValueError('managed_task_mode_off_forbidden_use_stop')
                bp["mode"] = mode
                if mode == "off" and bp.get("status") == "must_checkpoint":
                    bp["status"] = "running"
                    bp["manual_pause_requested"] = False
                    bp["pause_reason"] = None
            if max_ops_without_card is not None:
                if not isinstance(max_ops_without_card, int) or max_ops_without_card < 1:
                    raise ValueError("max_ops_without_card must be a positive int")
                bp["max_ops_without_card"] = max_ops_without_card
            if max_consecutive_errors is not None:
                if not isinstance(max_consecutive_errors, int) or max_consecutive_errors < 1:
                    raise ValueError("max_consecutive_errors must be a positive int")
                bp["max_consecutive_errors"] = max_consecutive_errors
            if max_empty_waits is not None:
                if not isinstance(max_empty_waits, int) or max_empty_waits < 1:
                    raise ValueError("max_empty_waits must be a positive int")
                bp["max_empty_waits"] = max_empty_waits
            self._save_meta_locked(meta)
        return self.get_session(sid)

    # ---------- Checkpoint Submission & Decision ----------

    def frozen_checkpoint_context(self, sid, card_id, verify_blobs=True):
        with self.lock:
            return read_frozen_context(self, sid, card_id, verify_blobs)

    @serialized_checkpoint
    def submit_checkpoint(
        self,
        *,
        title: str,
        problem: str,
        plan: str,
        claimed_outcome: str = "in_progress",
        verified_facts: Optional[list[str]] = None,
        open_questions: Optional[list[str]] = None,
        evidence_summary: str = "",
        workspace_dir: Optional[str] = None,
        blocking: bool = True,
        session_id: Optional[str] = None,
        external_session_id: Optional[str] = None,
        mcp_session_id: Optional[str] = None,
        evidence_builder: Optional[Callable[..., dict[str, Any]]] = None,
        _workflow_control: bool = False,
    ) -> tuple[dict[str, Any], Optional[threading.Event]]:
        if claimed_outcome not in VALID_CLAIMED_OUTCOMES:
            raise ValueError(f"invalid claimed_outcome: {claimed_outcome}")

        meta = self.resolve_or_create_session(
            session_id=session_id,
            external_session_id=external_session_id,
            workspace_dir=workspace_dir,
            mcp_session_id=mcp_session_id,
        )
        if meta.get("workflow") and not _workflow_control:
            raise ValueError("Managed checkpoint requires plan_revision and updates through the planning controller")
        sid = meta["session_id"]
        ws = workspace_dir or meta.get("workspace_dir")
        if meta.get('construction_pending'):
            raise ValueError('continuation construction is not registered')

        writers = outstanding_writers(self, sid)
        if writers:
            raise ValueError('checkpoint_busy: wait for admitted writing/execution calls to settle: ' + ', '.join(writers))

        # Admission and metadata are serialized by serialized_checkpoint; no
        # waiting for in-flight writers occurs under this lock.
        manifest = self.capture_workspace_snapshot(ws)

        # 2. Read previous checkpoint metadata and events at the same boundary.
        prev_card_id = meta.get("last_card_id")
        prev_card_seq = int(meta.get("last_card_seq", 0))
        prev_manifest = self.get_snapshot_manifest(sid, prev_card_id)
        interval_events = self.read_events(sid, after_seq=prev_card_seq)

        # 3. Compute objective evidence before publishing the card.
        objective_evidence: dict[str, Any] = {}
        if evidence_builder is not None:
            objective_evidence = evidence_builder(
                store=self,
                since_card_id=prev_card_id,
                events=interval_events,
                prev_manifest=prev_manifest,
                curr_manifest=manifest,
                claimed_outcome=claimed_outcome,
            )

        # 4. Commit card, manifest, and breakpoint state UNDER lock
        waiter: Optional[threading.Event] = None
        with self.lock:
            meta = self.get_session(sid)
            next_idx = int(meta.get("card_count", 0)) + 1
            card_id = f"C{next_idx:02d}"
            created_at = utc_now()
            should_pause = bool(blocking) and (_workflow_control or meta["breakpoint"].get("mode") != "off")

            snap_manifest_path = self._snapshots_dir(sid) / card_id / "manifest.json"
            atomic_write_json(snap_manifest_path, manifest)

            ev = self.append_event(
                sid,
                "card_submitted",
                {
                    "card_id": card_id,
                    "title": title,
                    "claimed_outcome": claimed_outcome,
                    "blocking": should_pause,
                    "file_count": manifest.get("file_count", 0),
                },
            )
            # Re-read meta after append_event incremented next_seq
            meta = self.get_session(sid)
            card: dict[str, Any] = {
                "schema": "checkpoint-card-1",
                "session_id": sid,
                "card_id": card_id,
                "index": next_idx,
                "created_at": created_at,
                "since_card_id": prev_card_id,
                "event_seq": ev["seq"],
                "title": title,
                "problem": problem,
                "plan": plan,
                "claimed_outcome": claimed_outcome,
                "verified_facts": list(verified_facts or []),
                "open_questions": list(open_questions or []),
                "evidence_summary": evidence_summary,
                "workspace_dir": manifest.get("workspace_dir") or ws,
                "snapshot": {
                    "available": manifest.get("available", False),
                    "file_count": manifest.get("file_count", 0),
                    "skipped_count": len(manifest.get("skipped") or []),
                    "quality": manifest.get('quality'),
                },
                "objective_evidence": objective_evidence,
                "decision": {
                    "status": "pending" if should_pause else "auto_continued",
                    "action": None if should_pause else "continue",
                    "guidance": "",
                    "decided_at": None if should_pause else created_at,
                },
            }
            card['continuation_freeze'] = freeze_context(self, sid, card, manifest)
            card['continuation_freeze_sha256'] = digest(card['continuation_freeze'])
            card['freeze_finalized'] = not _workflow_control
            atomic_write_json(self._cards_dir(sid) / f"{card_id}.json", card)

            meta["card_count"] = next_idx
            meta["last_card_id"] = card_id
            meta["last_card_seq"] = ev["seq"]
            bp = meta["breakpoint"]
            bp["ops_since_card"] = 0
            bp["readonly_ops_since_card"] = 0
            bp["consecutive_errors"] = 0
            bp["empty_waits"] = 0
            bp["manual_pause_requested"] = False
            bp["pause_reason"] = None
            if should_pause:
                bp["status"] = "paused"
                bp["active_checkpoint_id"] = card_id
                waiter = threading.Event()
                self._waiters[(sid, card_id)] = waiter
            else:
                bp["status"] = "running"
                bp["active_checkpoint_id"] = None
            self._save_meta_locked(meta)

        return card, waiter

    def decide_checkpoint(
        self,
        sid: str,
        card_id: str,
        *,
        action: str,
        guidance: str = "",
    ) -> dict[str, Any]:
        if self.get_session(sid).get("workflow"):
            raise ValueError("Managed approvals require revision and decision_id at /workflow/decide")
        if action not in VALID_DECISION_ACTIONS:
            raise ValueError(f"invalid decision action: {action}")
        with self.lock:
            meta = self.get_session(sid)
            card = self.get_card(sid, card_id)
            now = utc_now()
            card["decision"] = {
                "status": "decided",
                "action": action,
                "guidance": guidance,
                "decided_at": now,
            }
            atomic_write_json(self._cards_dir(sid) / f"{card_id}.json", card)

            bp = meta["breakpoint"]
            if bp.get("active_checkpoint_id") == card_id or bp.get("status") == "paused":
                bp["active_checkpoint_id"] = None
                bp["empty_waits"] = 0
                bp["status"] = "finished" if action == "abort" else "running"
            self._save_meta_locked(meta)

            waiter = self._waiters.get((sid, card_id))
            if waiter is not None:
                waiter.set()

        self.append_event(
            sid,
            "decision",
            {
                "card_id": card_id,
                "action": action,
                "guidance": guidance,
            },
        )
        return card

    def has_active_waiter(self, sid: str, card_id: str) -> bool:
        with self.lock:
            return self._active_waiters.get((sid, card_id), 0) > 0

    def wait_for_decision(
        self,
        sid: str,
        card_id: str,
        *,
        wait_seconds: float = 45.0,
        tick_interval: float = 15.0,
        on_tick: Optional[Callable[[float, float], None]] = None,
        count_empty_wait: bool = False,
    ) -> dict[str, Any]:
        """Wait OUTSIDE lock for an operator decision, firing periodic on_tick callbacks (for SSE keepalive)."""
        wait_seconds = max(0.05, min(float(wait_seconds), 3600.0))
        tick_interval = max(0.05, float(tick_interval))

        def _decided_payload(dec: dict[str, Any]) -> dict[str, Any]:
            res: dict[str, Any] = {
                "status": "decided",
                "session_id": sid,
                "checkpoint_id": card_id,
                "action": dec.get("action"),
                "guidance": dec.get("guidance", ""),
            }
            if dec.get("action") == "task_stop":
                res["fixed_reply"] = "观测任务已停止"
                res["conclude_turn"] = True
            return res

        with self.lock:
            card = self.get_card(sid, card_id)
            if card.get("decision", {}).get("status") in ("decided", "auto_continued"):
                return _decided_payload(card["decision"])
            waiter = self._waiters.get((sid, card_id))
            if waiter is None:
                waiter = threading.Event()
                self._waiters[(sid, card_id)] = waiter
            self._active_waiters[(sid, card_id)] = self._active_waiters.get((sid, card_id), 0) + 1

        started = time.monotonic()
        deadline = started + wait_seconds
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                slice_sec = min(tick_interval, remaining)
                if waiter.wait(timeout=slice_sec):
                    break
                if on_tick is not None:
                    try:
                        on_tick(time.monotonic() - started, wait_seconds)
                    except Exception:
                        # Client disconnected; leave session paused for reconnect via hl_wait_decision
                        break
        finally:
            with self.lock:
                cur = self._active_waiters.get((sid, card_id), 0) - 1
                if cur <= 0:
                    self._active_waiters.pop((sid, card_id), None)
                else:
                    self._active_waiters[(sid, card_id)] = cur

        with self.lock:
            card = self.get_card(sid, card_id)
            dec = card.get("decision", {})
            if dec.get("status") in ("decided", "auto_continued"):
                self._waiters.pop((sid, card_id), None)
                return _decided_payload(dec)
            meta = self.get_session(sid)
            bp = meta["breakpoint"]
            if count_empty_wait:
                bp["empty_waits"] = int(bp.get("empty_waits", 0)) + 1
                self._save_meta_locked(meta)
            empty_waits = int(bp.get("empty_waits", 0))
            if self.tasks.is_task(sid):
                return {
                    "status": "waiting_human",
                    "parked": True,
                    "auto_wakeup": True,
                    "session_id": sid,
                    "checkpoint_id": card_id,
                    "empty_waits": empty_waits,
                    "message": (
                        f"操作员尚未完成断点 {card_id} 审批。请立刻结束本轮（禁止继续轮询 hl_wait_decision，"
                        f"禁止调用其他工具，也不要展开解释），仅简短回复：「等待操作员在 HumanLoop 审批 {card_id}」。"
                        "操作员审批后系统会自动唤醒你继续执行。"
                    ),
                }
            max_empty = int(bp.get("max_empty_waits", 3))
            if empty_waits >= max_empty:
                return {
                    "status": "wait_limit_reached",
                    "session_id": sid,
                    "checkpoint_id": card_id,
                    "empty_waits": empty_waits,
                    "message": (
                        f"已连续等待 {empty_waits} 轮仍未收到人工审批。会话保持暂停锁定，"
                        "请停止继续轮询并安全等待操作员恢复，不要执行其他修改工具。"
                    ),
                }
            return {
                "status": "waiting_human",
                "session_id": sid,
                "checkpoint_id": card_id,
                "empty_waits": empty_waits,
                "message": (
                    f"操作员仍在审阅断点 {card_id}。请调用 hl_wait_decision(checkpoint_id='{card_id}') 继续等待，"
                    "放行前不要执行其他工具。"
                ),
            }

    def family_lineage(self, sid: str) -> dict[str, Any]:
        """Return parent chain and direct/indirect child sessions in the same branch tree."""
        all_sessions = self.list_sessions()
        by_id = {s["session_id"]: s for s in all_sessions}
        if sid not in by_id:
            raise KeyError(f"session not found: {sid}")
        root = sid
        seen = {root}
        while by_id[root].get("parent_session_id") in by_id:
            parent = by_id[root]["parent_session_id"]
            if parent in seen:
                break
            seen.add(parent)
            root = parent

        nodes = []
        queue = [root]
        visited = set()
        while queue:
            cur = queue.pop(0)
            if cur in visited or cur not in by_id:
                continue
            visited.add(cur)
            s = by_id[cur]
            nodes.append({
                "session_id": cur,
                "title": s.get("title"),
                "parent_session_id": s.get("parent_session_id"),
                "parent_checkpoint_id": s.get("parent_checkpoint_id"),
                "workspace_dir": s.get("workspace_dir"),
                "card_count": s.get("card_count", 0),
                "status": s.get("breakpoint", {}).get("status"),
            })
            for other in all_sessions:
                if other.get("parent_session_id") == cur and other["session_id"] not in visited:
                    queue.append(other["session_id"])

        return {"root_session_id": root, "current_session_id": sid, "nodes": nodes}
