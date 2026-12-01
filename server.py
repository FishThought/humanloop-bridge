"""Multi-threaded HumanLoop Bridge HTTP server: MCP Streamable HTTP + Hook API + Control REST API."""

from __future__ import annotations

import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import traceback
from typing import Any, Optional
import urllib.parse

from brancher import create_branch
from cli import init_dsh_project
from dsh_log_parser import discover_dsh_logs, sync_dsh_log
from mcp_protocol import McpHandler
from store import BridgeStore

SERVER_VERSION = "0.1.2"
MAX_BODY_BYTES = 16 * 1024 * 1024
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}


class _BridgeThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class BridgeApp:
    """Application state shared across request handler threads."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        auth_enabled: bool = True,
        auth_token: Optional[str] = None,
        keepalive_interval: float = 15.0,
        extra_humanloop_prefixes: tuple[str, ...] = (),
    ) -> None:
        self.store = BridgeStore(data_dir, extra_humanloop_prefixes=extra_humanloop_prefixes)
        self.auth_enabled = auth_enabled
        self.auth_token = self.store.ensure_auth_token(auth_token) if auth_enabled else None
        self.mcp = McpHandler(self.store, keepalive_interval=keepalive_interval)
        self.server_url = "http://127.0.0.1:8766"

    def check_auth(self, headers: Any, query: dict[str, list[str]]) -> bool:
        if not self.auth_enabled or not self.auth_token:
            return True
        candidate = headers.get("X-HLB-Token")
        if not candidate:
            auth = headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                candidate = auth[7:].strip()
        if not candidate:
            qtok = query.get("token")
            if qtok:
                candidate = qtok[0]
        if not candidate:
            return False
        return hmac.compare_digest(str(candidate), self.auth_token)


def _make_handler(app: BridgeApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            if os.environ.get("HLB_VERBOSE") == "1":
                super().log_message(format, *args)

        def _send_json(
            self,
            status: int,
            payload: Any,
            *,
            extra_headers: Optional[dict[str, str]] = None,
        ) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _send_empty(
            self,
            status: int,
            *,
            extra_headers: Optional[dict[str, str]] = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()

        def _read_json_body(self) -> Any:
            length_str = self.headers.get("Content-Length")
            if not length_str:
                return {}
            try:
                length = int(length_str)
            except ValueError:
                raise ValueError("invalid Content-Length") from None
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError("request body too large")
            raw = self.rfile.read(length)
            if not raw.strip():
                return {}
            return json.loads(raw.decode("utf-8"))

        def _parsed(self) -> tuple[str, dict[str, list[str]]]:
            parsed = urllib.parse.urlsplit(self.path)
            return parsed.path, urllib.parse.parse_qs(parsed.query)

        def _require_auth(self, query: dict[str, list[str]]) -> bool:
            if app.check_auth(self.headers, query):
                return True
            self._send_json(401, {"error": "unauthorized; provide X-HLB-Token"})
            return False

        def _send_static(self, rel_path: str) -> None:
            clean = Path(rel_path)
            if clean.is_absolute() or ".." in clean.parts:
                self._send_json(400, {"error": "invalid static path"})
                return
            root = STATIC_DIR.resolve()
            target = (root / clean).resolve()
            if os.path.commonpath([str(root), str(target)]) != str(root) or not target.is_file():
                self._send_json(404, {"error": f"static file not found: {rel_path}"})
                return
            raw = target.read_bytes()
            ctype = STATIC_TYPES.get(target.suffix.lower(), "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        # ---------- GET ----------

        def do_GET(self) -> None:
            path, query = self._parsed()
            if path in ("/", "/index.html"):
                self._send_static("index.html")
                return
            if path.startswith("/static/"):
                self._send_static(path[len("/static/"):])
                return
            if path == "/api/health":
                self._send_json(200, {"ok": True, "auth_required": app.auth_enabled, "version": SERVER_VERSION})
                return
            if path == "/mcp":
                if not self._require_auth(query):
                    return
                self._send_json(
                    405,
                    {"error": "GET /mcp SSE stream is not supported; use POST /mcp"},
                    extra_headers={"Allow": "POST, DELETE"},
                )
                return
            if not self._require_auth(query):
                return

            parts = [p for p in path.strip("/").split("/") if p]
            try:
                if parts == ["api", "runtime-info"]:
                    self._send_json(200, {
                        "plugin_dir": str(Path(__file__).resolve().parent),
                        "python_executable": sys.executable,
                        "server_url": app.server_url,
                        "data_dir": str(app.store.data_dir),
                        "auth_enabled": app.auth_enabled,
                    })
                    return
                if parts == ["api", "dsh", "logs"]:
                    limit = int((query.get("limit") or ["20"])[0])
                    self._send_json(200, discover_dsh_logs(limit=limit))
                    return
                if parts == ["api", "sessions"]:
                    self._send_json(200, {"sessions": app.store.list_sessions()})
                    return
                if len(parts) == 3 and parts[:2] == ["api", "sessions"]:
                    sid = parts[2]
                    meta = app.store.get_session(sid)
                    self._send_json(200, {"session": meta, "family": app.store.family_lineage(sid)})
                    return
                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "cards":
                    sid = parts[2]
                    app.store.get_session(sid)
                    self._send_json(200, {"cards": app.store.list_cards(sid)})
                    return
                if len(parts) == 5 and parts[:2] == ["api", "sessions"] and parts[3] == "cards":
                    sid, cid = parts[2], parts[4]
                    self._send_json(200, {"card": app.store.get_card(sid, cid)})
                    return
                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "trace":
                    sid = parts[2]
                    app.store.get_session(sid)
                    after_seq = int((query.get("after_seq") or ["0"])[0])
                    self._send_json(200, {"events": app.store.read_events(sid, after_seq=after_seq)})
                    return
                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "family":
                    sid = parts[2]
                    self._send_json(200, app.store.family_lineage(sid))
                    return
                self._send_json(404, {"error": f"not found: {path}"})
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except RuntimeError as exc:
                self._send_json(500, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc(file=sys.stderr)
                self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

        # ---------- DELETE ----------

        def do_DELETE(self) -> None:
            path, query = self._parsed()
            if not self._require_auth(query):
                return
            if path == "/mcp":
                mcp_sid = self.headers.get("Mcp-Session-Id")
                app.mcp.delete_session(mcp_sid)
                self._send_empty(204)
                return
            self._send_json(404, {"error": f"not found: {path}"})

        # ---------- POST ----------

        def do_POST(self) -> None:
            path, query = self._parsed()
            if not self._require_auth(query):
                return

            if path == "/mcp":
                self._handle_mcp_post(query)
                return

            try:
                body = self._read_json_body()
                if not isinstance(body, dict):
                    raise ValueError("JSON body must be an object")
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": str(exc)})
                return

            parts = [p for p in path.strip("/").split("/") if p]
            try:
                # Hook endpoints
                if parts == ["api", "hooks", "pre"]:
                    res = app.store.handle_pre_tool(
                        tool_name=str(body.get("tool_name") or ""),
                        tool_input=body.get("tool_input"),
                        session_id=body.get("session_id") or self.headers.get("X-HLB-Session"),
                        external_session_id=body.get("external_session_id"),
                        workspace_dir=body.get("workspace_dir"),
                        transcript_path=body.get("transcript_path"),
                    )
                    self._send_json(200, res)
                    return

                if parts == ["api", "hooks", "post"]:
                    res = app.store.handle_post_tool(
                        tool_name=str(body.get("tool_name") or ""),
                        tool_input=body.get("tool_input"),
                        tool_response=body.get("tool_response"),
                        session_id=body.get("session_id") or self.headers.get("X-HLB-Session"),
                        external_session_id=body.get("external_session_id"),
                        workspace_dir=body.get("workspace_dir"),
                        transcript_path=body.get("transcript_path"),
                    )
                    self._send_json(200, res)
                    return

                if parts == ["api", "hooks", "stop"]:
                    res = app.store.handle_stop(
                        session_id=body.get("session_id") or self.headers.get("X-HLB-Session"),
                        external_session_id=body.get("external_session_id"),
                        workspace_dir=body.get("workspace_dir"),
                        transcript_path=body.get("transcript_path"),
                        reason=str(body.get("reason") or "turn_stop"),
                    )
                    self._send_json(200, res)
                    return

                # Session control endpoints
                if parts == ["api", "sessions"]:
                    meta = app.store.create_session(
                        workspace_dir=body.get("workspace_dir"),
                        title=body.get("title"),
                        agent_kind=str(body.get("agent_kind") or "dsh"),
                        external_session_id=body.get("external_session_id"),
                        mode=str(body.get("mode") or "card"),
                    )
                    self._send_json(201, {"session": meta})
                    return

                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "pause":
                    sid = parts[2]
                    meta = app.store.request_manual_pause(sid, reason=str(body.get("reason") or "操作员手动下断点"))
                    self._send_json(200, {"session": meta})
                    return

                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "mode":
                    sid = parts[2]
                    meta = app.store.update_mode(
                        sid,
                        mode=body.get("mode"),
                        max_ops_without_card=body.get("max_ops_without_card"),
                        max_consecutive_errors=body.get("max_consecutive_errors"),
                        max_empty_waits=body.get("max_empty_waits"),
                    )
                    self._send_json(200, {"session": meta})
                    return

                if len(parts) == 6 and parts[:2] == ["api", "sessions"] and parts[3] == "checkpoints" and parts[5] == "decide":
                    sid, cid = parts[2], parts[4]
                    card = app.store.decide_checkpoint(
                        sid,
                        cid,
                        action=str(body.get("action") or "continue"),
                        guidance=str(body.get("guidance") or ""),
                    )
                    self._send_json(200, {"card": card})
                    return

                if len(parts) == 6 and parts[:2] == ["api", "sessions"] and parts[3] == "cards" and parts[5] == "branch":
                    sid, cid = parts[2], parts[4]
                    res = create_branch(
                        app.store,
                        sid,
                        cid,
                        guidance=str(body.get("guidance") or ""),
                        title=body.get("title"),
                        target_dir=body.get("target_dir"),
                        strategy=str(body.get("strategy") or "copy"),
                    )
                    self._send_json(201, res)
                    return

                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "import-dsh-log":
                    sid = parts[2]
                    log_path = (body.get("path") or "").strip() or app.store.get_session(sid).get("transcript_path")
                    if not log_path and body.get("auto_latest"):
                        disc = discover_dsh_logs(limit=1)
                        if disc["logs"]:
                            log_path = disc["logs"][0]["path"]
                    if not log_path:
                        raise ValueError("log path is required (or use 扫描日志 to select a discovered file)")
                    res = sync_dsh_log(app.store, sid, log_path)
                    self._send_json(200, res)
                    return

                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "init-dsh-hooks":
                    sid = parts[2]
                    meta = app.store.get_session(sid)
                    project_dir = (body.get("project_dir") or "").strip() or meta.get("workspace_dir")
                    if not project_dir:
                        raise ValueError("project_dir is required (session has no bound workspace_dir)")
                    server_url = (body.get("server") or "").strip() or app.server_url
                    no_auth = (
                        bool(body["no_auth"])
                        if "no_auth" in body and body["no_auth"] is not None
                        else (not app.auth_enabled)
                    )
                    res = init_dsh_project(
                        project_dir,
                        data_dir=app.store.data_dir,
                        server_url=server_url,
                        transport=str(body.get("transport") or "streamable-http"),
                        no_auth=no_auth,
                        fail_closed=bool(body.get("fail_closed", False)),
                        token=app.auth_token,
                    )
                    self._send_json(200, res)
                    return

                self._send_json(404, {"error": f"not found: {path}"})
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            except FileNotFoundError as exc:
                self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except RuntimeError as exc:
                self._send_json(500, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc(file=sys.stderr)
                self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

        def _handle_mcp_post(self, query: dict[str, list[str]]) -> None:
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
                return

            accept = (self.headers.get("Accept") or "").lower()
            accept_sse = "text/event-stream" in accept
            mcp_sid = self.headers.get("Mcp-Session-Id")
            default_sid = self.headers.get("X-HLB-Session") or (query.get("session") or [None])[0]
            default_ws = (query.get("workspace") or [None])[0]

            sse_started = False

            def start_sse(extra_headers: dict[str, str]) -> None:
                nonlocal sse_started
                if sse_started:
                    return
                sse_started = True
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                for k, v in extra_headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.flush()
                self.close_connection = True

            def write_sse_comment(comment: str) -> None:
                self.wfile.write(f": {comment}\n\n".encode("utf-8"))
                self.wfile.flush()

            def write_sse_json(obj: dict[str, Any]) -> None:
                data = json.dumps(obj, ensure_ascii=False)
                self.wfile.write(f"event: message\ndata: {data}\n\n".encode("utf-8"))
                self.wfile.flush()

            status, extra_headers, resp_json, streamed = app.mcp.handle_message(
                body,
                mcp_session_id=mcp_sid,
                default_session_id=default_sid,
                default_workspace=default_ws,
                accept_sse=accept_sse,
                start_sse=start_sse,
                write_sse_comment=write_sse_comment,
                write_sse_json=write_sse_json,
            )
            if streamed:
                return
            if resp_json is None:
                self._send_empty(status, extra_headers=extra_headers)
                return
            self._send_json(status, resp_json, extra_headers=extra_headers)

    return Handler


class BridgeServer:
    """Lifecycle wrapper for starting/stopping the threaded HTTP server cleanly."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 8766,
        data_dir: Path | str = Path(__file__).resolve().parent / ".runtime",
        auth_enabled: bool = True,
        auth_token: Optional[str] = None,
        keepalive_interval: float = 15.0,
        extra_humanloop_prefixes: tuple[str, ...] = (),
    ) -> None:
        self.app = BridgeApp(
            data_dir,
            auth_enabled=auth_enabled,
            auth_token=auth_token,
            keepalive_interval=keepalive_interval,
            extra_humanloop_prefixes=extra_humanloop_prefixes,
        )
        self.httpd = _BridgeThreadingHTTPServer((host, port), _make_handler(self.app))
        self.host, self.port = self.httpd.server_address[0], int(self.httpd.server_address[1])
        self.app.server_url = self.base_url
        self._thread: Optional[threading.Thread] = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start_background(self) -> None:
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3)


def main() -> int:
    parser = argparse.ArgumentParser(description="HumanLoop Bridge Server")
    parser.add_argument("--host", default=os.environ.get("HLB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("HLB_PORT", "8766")))
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("HLB_DATA_DIR", str(Path(__file__).resolve().parent / ".runtime")),
    )
    parser.add_argument("--no-auth", action="store_true", help="Disable X-HLB-Token authentication")
    parser.add_argument("--token", default=os.environ.get("HLB_TOKEN"))
    parser.add_argument("--keepalive-interval", type=float, default=15.0)
    args = parser.parse_args()

    srv = BridgeServer(
        host=args.host,
        port=args.port,
        data_dir=args.data_dir,
        auth_enabled=not args.no_auth,
        auth_token=args.token,
        keepalive_interval=args.keepalive_interval,
    )
    print(f"HumanLoop Bridge listening on {srv.base_url}", flush=True)
    if srv.app.auth_enabled:
        print(f"Auth token file: {srv.app.store.auth_token_path}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
