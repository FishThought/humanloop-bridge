"""Multi-frame streaming parser for DeepSeek Harness (dsh) session.jsonl.zstd logs."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Optional

from store import BridgeStore, utc_now

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_WIN_ENV_RE = re.compile(r"%([^%]+)%")
_SCAN_SKIP_DIRS = {
    ".git",
    "node_modules",
    "Cache",
    "Code Cache",
    "GPUCache",
    "Crashpad",
    "DawnCache",
    "blob_storage",
    "__pycache__",
}


def expand_user_path(raw: Path | str) -> Path:
    """Expand surrounding quotes, Windows %VAR%, POSIX $VAR, and ~ into a resolved Path."""
    text = str(raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()

    env_upper = {k.upper(): v for k, v in os.environ.items()}
    home_str = str(Path.home())

    def _replace_win_env(match: re.Match[str]) -> str:
        key = match.group(1)
        upper = key.upper()
        if upper in env_upper:
            return env_upper[upper]
        if upper in ("USERPROFILE", "HOME"):
            return home_str
        return match.group(0)

    text = _WIN_ENV_RE.sub(_replace_win_env, text)
    text = os.path.expandvars(text)
    text = os.path.expanduser(text)
    return Path(text).resolve()


def _default_dsh_scan_roots(extra_roots: Optional[list[Path | str]] = None) -> list[Path]:
    candidates: list[Path] = []
    if extra_roots:
        for item in extra_roots:
            if item:
                candidates.append(expand_user_path(item))

    env_roots = os.environ.get("HLB_DSH_LOG_ROOTS", "").strip()
    if env_roots:
        for part in env_roots.split(os.pathsep):
            if part.strip():
                candidates.append(expand_user_path(part))

    dsh_home = os.environ.get("DSH_HOME", "").strip()
    if dsh_home:
        dh = expand_user_path(dsh_home)
        candidates.append(dh / "sessions")
        candidates.append(dh)

    home = Path.home()
    candidates.extend([
        home / ".dsh" / "sessions",
        home / ".dsh",
        home / ".local" / "share" / "dsh",
        home / ".config" / "dsh",
    ])

    for env_key in ("APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        val = os.environ.get(env_key, "").strip()
        if not val:
            continue
        base = expand_user_path(val)
        for sub in ("dsh", "DeepSeek Harness", "deepseek-harness", "DeepSeek"):
            candidates.append(base / sub)

    seen: set[str] = set()
    existing: list[Path] = []
    for c in candidates:
        try:
            real = c.resolve()
        except OSError:
            continue
        key = str(real).lower() if os.name == "nt" else str(real)
        if key in seen:
            continue
        if real.is_dir():
            seen.add(key)
            existing.append(real)
    return existing


def discover_dsh_logs(
    *,
    limit: int = 20,
    extra_roots: Optional[list[Path | str]] = None,
    max_depth: int = 6,
) -> dict[str, Any]:
    """Scan local dsh directories for session.jsonl.zstd / .jsonl logs sorted by mtime desc."""
    roots = _default_dsh_scan_roots(extra_roots)
    found: dict[str, dict[str, Any]] = {}

    for root in roots:
        root_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            cur = Path(dirpath)
            depth = len(cur.parts) - root_depth
            if depth >= max_depth:
                dirnames[:] = []
            else:
                dirnames[:] = [d for d in dirnames if d not in _SCAN_SKIP_DIRS]

            for fname in filenames:
                low = fname.lower()
                is_match = (
                    low.endswith(".jsonl.zstd")
                    or low.endswith(".jsonl.zst")
                    or low == "session.jsonl"
                )
                if not is_match:
                    continue
                fpath = cur / fname
                try:
                    real = fpath.resolve()
                    st = real.stat()
                except OSError:
                    continue
                if not real.is_file():
                    continue
                key = str(real).lower() if os.name == "nt" else str(real)
                if key in found:
                    continue
                mtime_iso = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S UTC"
                )
                found[key] = {
                    "path": str(real),
                    "filename": real.name,
                    "parent": real.parent.name,
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "mtime_iso": mtime_iso,
                }

    ordered = sorted(found.values(), key=lambda x: int(x["mtime_ns"]), reverse=True)
    capped = ordered[: max(1, min(int(limit), 100))]
    return {
        "logs": capped,
        "total_found": len(ordered),
        "searched_roots": [str(r) for r in roots],
    }


def count_zstd_frames(path: Path | str) -> int:
    """Count zstd frame magic occurrences for diagnostics."""
    data = Path(path).read_bytes()
    count = 0
    pos = 0
    while True:
        idx = data.find(ZSTD_MAGIC, pos)
        if idx < 0:
            break
        count += 1
        pos = idx + len(ZSTD_MAGIC)
    return count


def _decode_zstd_via_node(p: Path) -> Optional[list[str]]:
    """Decode multi-frame zstd via bundled lib/zstd-cat.mjs using Node 22.15+ built-in zlib."""
    script = Path(__file__).resolve().parent / "lib" / "zstd-cat.mjs"
    if not script.is_file():
        return None

    candidates: list[tuple[str, bool]] = []
    node_in_path = shutil.which("node")
    if node_in_path:
        candidates.append((node_in_path, False))
    env_node = os.environ.get("HLB_NODE_BIN", "").strip()
    if env_node and Path(env_node).is_file():
        is_plain_node = Path(env_node).stem.lower() == "node"
        candidates.append((env_node, not is_plain_node))

    last_err = ""
    for binary, needs_electron_flag in candidates:
        env = dict(os.environ)
        if needs_electron_flag:
            env["ELECTRON_RUN_AS_NODE"] = "1"
        try:
            with subprocess.Popen(
                [binary, str(script), str(p)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            ) as proc:
                assert proc.stdout is not None and proc.stderr is not None
                lines = []
                for raw_line in proc.stdout:
                    text = raw_line.decode("utf-8", errors="replace").strip()
                    if text:
                        lines.append(text)
                stderr_data = proc.stderr.read().decode("utf-8", errors="replace").strip()
                ret = proc.wait(timeout=30)
            if ret == 0:
                return lines
            last_err = stderr_data[:300]
        except OSError as exc:
            last_err = str(exc)

    if last_err:
        raise RuntimeError(
            f"decoding .jsonl.zstd failed (install `pip install zstandard` or `zstd` CLI; node fallback: {last_err})"
        )
    return None


def read_dsh_log_lines(path: Path | str) -> list[str]:
    """Read all lines from a plain .jsonl or multi-frame concatenated .jsonl.zstd log.

    Tries: 1) Python zstandard (read_across_frames=True), 2) `zstd` CLI, 3) Node 22.15+ built-in node:zlib.
    """
    p = expand_user_path(path)
    if not p.is_file():
        raise FileNotFoundError(f"dsh log not found: {p}")

    if p.suffix.lower() in (".zstd", ".zst"):
        # 1) Pure-Python zstandard stream_reader (fastest when installed)
        try:
            import io
            import zstandard  # type: ignore

            dctx = zstandard.ZstdDecompressor()
            lines = []
            with p.open("rb") as fh:
                with dctx.stream_reader(fh, read_across_frames=True) as reader:
                    text_stream = io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
                    for raw_line in text_stream:
                        text = raw_line.strip()
                        if text:
                            lines.append(text)
            return lines
        except ImportError:
            pass

        # 2) Native zstd CLI
        zstd_bin = shutil.which("zstd")
        if zstd_bin:
            with subprocess.Popen(
                [zstd_bin, "-dc", "--stdout", str(p)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as proc:
                assert proc.stdout is not None and proc.stderr is not None
                lines = []
                for raw_line in proc.stdout:
                    text = raw_line.decode("utf-8", errors="replace").strip()
                    if text:
                        lines.append(text)
                stderr_data = proc.stderr.read().decode("utf-8", errors="replace")
                ret = proc.wait(timeout=30)
            if ret != 0:
                raise RuntimeError(f"zstd decode failed (rc={ret}): {stderr_data.strip()[:400]}")
            return lines

        # 3) Zero-install fallback via Node 22.15+ / dsh Electron built-in node:zlib
        node_lines = _decode_zstd_via_node(p)
        if node_lines is not None:
            return node_lines

        raise RuntimeError(
            "decoding .jsonl.zstd requires `pip install zstandard`, `zstd` in PATH, or Node 22.15+"
        )

    lines = []
    with p.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            text = line.strip()
            if text:
                lines.append(text)
    return lines


def normalize_dsh_record(record: dict[str, Any], line_no: int) -> dict[str, Any]:
    """Normalize a raw dsh SessionEvent JSON object into a canonical bridge event payload."""
    dsh_type = str(record.get("type") or record.get("event") or record.get("kind") or "unknown")
    dsh_seq = record.get("seq", line_no)
    ts = record.get("ts") or record.get("timestamp") or record.get("time") or utc_now()
    data = record.get("data") if isinstance(record.get("data"), dict) else record

    summary = ""
    tool_name = None
    failed = False

    if dsh_type in ("turn/start", "turn/end"):
        summary = f"{dsh_type} turn={data.get('turn', '')} reason={data.get('reason', '')}".strip()
    elif dsh_type in ("user/message", "assistant/message"):
        content = data.get("content") or data.get("text") or ""
        if isinstance(content, list):
            content = " ".join(
                str(b.get("text", "")) for b in content if isinstance(b, dict)
            )
        summary = str(content).strip()[:300]
    elif dsh_type == "tool/call":
        tool_name = str(data.get("name") or data.get("tool") or data.get("tool_name") or "")
        args = data.get("arguments") or data.get("input") or data.get("args") or {}
        summary = f"call {tool_name}: {json.dumps(args, ensure_ascii=False)[:240]}"
    elif dsh_type == "tool/result":
        tool_name = str(data.get("name") or data.get("tool") or data.get("tool_name") or "")
        exit_code = data.get("exit_code") if isinstance(data.get("exit_code"), int) else None
        failed = bool(data.get("is_error") or data.get("error") or (exit_code is not None and exit_code != 0))
        out = data.get("output") or data.get("result") or data.get("content") or data.get("error") or ""
        summary = f"result {tool_name} failed={failed}: {str(out)[:240]}"
    elif dsh_type.startswith("compaction/"):
        summary = str(data.get("summary") or data.get("reason") or dsh_type)[:300]
    elif dsh_type.startswith("hook/"):
        summary = f"{dsh_type} hook={data.get('hook') or data.get('event') or ''} exit={data.get('exit_code', '')}".strip()
    else:
        summary = json.dumps(data, ensure_ascii=False)[:260]

    return {
        "dsh_seq": dsh_seq,
        "dsh_type": dsh_type,
        "dsh_ts": ts,
        "line_no": line_no,
        "tool_name": tool_name,
        "failed": failed,
        "summary": summary,
    }


def sync_dsh_log(store: BridgeStore, sid: str, log_path: Path | str) -> dict[str, Any]:
    """Incrementally sync a dsh session.jsonl.zstd file into a session's event stream.

    Short-circuits on unchanged (size, mtime_ns), decodes OUTSIDE store.lock, and detects
    truncation/line-count regression explicitly instead of silently swallowing lines.
    """
    p = expand_user_path(log_path)
    if not p.is_file():
        raise FileNotFoundError(f"dsh log not found: {p}")

    st = os.stat(p)
    size = st.st_size
    mtime_ns = st.st_mtime_ns
    p_str = str(p)

    meta = store.get_session(sid)
    prev = dict(meta.get("dsh_log_sync") or {})
    if (
        prev.get("path") == p_str
        and prev.get("size") == size
        and prev.get("mtime_ns") == mtime_ns
    ):
        return {
            "session_id": sid,
            "path": p_str,
            "unchanged": True,
            "reset_detected": False,
            "imported_count": 0,
            "total_lines": int(prev.get("imported_lines", 0)),
        }

    # Decode OUTSIDE store.lock
    lines = read_dsh_log_lines(p)
    total_lines = len(lines)
    frames = count_zstd_frames(p) if p.suffix.lower() in (".zstd", ".zst") else 0

    same_file = prev.get("path") == p_str
    prev_lines = int(prev.get("imported_lines", 0)) if same_file else 0
    prev_size = int(prev.get("size", 0)) if same_file else 0

    reset_detected = False
    start_idx = prev_lines
    if same_file and (size < prev_size or total_lines < prev_lines):
        reset_detected = True
        start_idx = 0

    if reset_detected:
        store.append_event(
            sid,
            "dsh_log_reset",
            {
                "path": p_str,
                "previous_lines": prev_lines,
                "current_lines": total_lines,
                "previous_size": prev_size,
                "current_size": size,
            },
        )

    imported = 0
    parse_errors = 0
    for idx in range(start_idx, total_lines):
        raw = lines[idx]
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                parse_errors += 1
                continue
        except ValueError:
            parse_errors += 1
            continue
        norm = normalize_dsh_record(obj, idx + 1)
        store.append_event(sid, "dsh_event", norm)
        imported += 1

    with store.lock:
        meta = store.get_session(sid)
        meta["transcript_path"] = p_str
        sync_info = dict(meta.get("dsh_log_sync") or {})
        sync_info.update({
            "path": p_str,
            "size": size,
            "mtime_ns": mtime_ns,
            "imported_lines": total_lines,
            "imported_events": (0 if reset_detected else int(sync_info.get("imported_events", 0))) + imported,
            "reset_count": int(sync_info.get("reset_count", 0)) + (1 if reset_detected else 0),
            "zstd_frames": frames,
            "parse_errors": parse_errors,
            "synced_at": utc_now(),
        })
        meta["dsh_log_sync"] = sync_info
        store._save_meta_locked(meta)

    return {
        "session_id": sid,
        "path": p_str,
        "unchanged": False,
        "reset_detected": reset_detected,
        "imported_count": imported,
        "total_lines": total_lines,
        "zstd_frames": frames,
        "parse_errors": parse_errors,
    }
