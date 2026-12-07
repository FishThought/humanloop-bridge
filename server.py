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
import time
import traceback
from contracts import ContractError
from delivery_matrix import project_delivery
from typing import Any, Optional
import urllib.parse

from brancher import create_branch, get_build, BuildFailure
from cli import init_dsh_project
from dsh_catalog import catalog as dsh_catalog_snapshot
from dsh_log_parser import discover_dsh_logs, sync_dsh_log
from mcp_protocol import McpHandler
from store import BridgeStore
from trace_ui import TraceUIService

from build_identity import loaded_identity
from trusted_readers import TrustedReaders,BranchConflict
from anchor_branches import AnchorBranches
from branch_compare import compare as compare_branches

SERVER_BUILD = loaded_identity()
SERVER_VERSION = SERVER_BUILD["package_version"]
MAX_BODY_BYTES = 16 * 1024 * 1024
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


def load_reader_sources(data_dir,explicit_config=None):
    """Local startup configuration only; explicit failures never fall back."""
    from continuation_build import _no_links
    selected=explicit_config or os.environ.get('HLB_READER_SOURCES_CONFIG')
    path=Path(selected) if selected else Path(data_dir)/'reader-sources.json'
    path=path.expanduser().absolute()
    _no_links(path)
    if not selected and not path.exists():return {}
    value=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value,dict):raise ValueError('reader_sources_config_object_required')
    return value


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
        reader_sources=None,
    ) -> None:
        self.closing = threading.Event()
        self.trace_ui = None
        self.trace_ui_lock = threading.Lock()
        self.store = BridgeStore(data_dir, extra_humanloop_prefixes=extra_humanloop_prefixes)
        self.readers=TrustedReaders(self.store,reader_sources if reader_sources is not None else load_reader_sources(data_dir))
        self.store.tasks.decisions.readers=self.readers
        self.store.tasks.explanations.readers=self.readers
        self.store.tasks.receipt_provider=self.readers.receipt_for
        self.anchor_branches=AnchorBranches(self.store,self.readers)
        self.auth_enabled = auth_enabled
        self.auth_token = self.store.ensure_auth_token(auth_token) if auth_enabled else None
        self.mcp = McpHandler(self.store, keepalive_interval=keepalive_interval)
        self.server_url = "http://127.0.0.1:8777"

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
            if path=='/reader':
                from translator.observer import READER_HTML
                raw=READER_HTML.encode('utf-8');self.send_response(200)
                self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(raw)))
                self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(raw);return
            if path.startswith('/reader-assets/'):
                from translator.observer import READER_ASSETS
                name=path[len('/reader-assets/'):];raw=READER_ASSETS.get(name)
                if raw is None:self._send_json(404,{'error':'reader_asset_missing'});return
                self.send_response(200);self.send_header('Content-Type','text/css; charset=utf-8' if name.endswith('.css') else 'text/javascript; charset=utf-8')
                self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
            if path in ("/", "/index.html"):
                if (STATIC_DIR / "next" / "index.html").is_file():
                    raw_query = urllib.parse.urlsplit(self.path).query
                    location = "/static/next/index.html" + (f"?{raw_query}" if raw_query else "")
                    self._send_empty(302, extra_headers={"Location": location, "Cache-Control": "no-store"})
                    return
                self._send_static("index.html")
                return
            if path.startswith("/static/"):
                self._send_static(path[len("/static/"):])
                return
            if path == "/api/health":
                self._send_json(200, {"ok": True, "auth_required": app.auth_enabled, "version": SERVER_VERSION, "capabilities": SERVER_BUILD["capabilities"], "build": SERVER_BUILD})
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

            if path.startswith('/api/trace-ui/'):
                self._trace_ui_route('GET', path);return
            parts = [p for p in path.strip("/").split("/") if p]
            try:
                if len(parts)>=4 and parts[:2]==['api','readers']:
                    if len(parts)==5 and parts[3]=='study':
                        service=app.store.tasks.study
                        if parts[4]=='candidates':value=service.candidates(parts[2],(query.get('snapshot_id') or [''])[0])
                        elif parts[4]=='state':value=service.state(parts[2],(query.get('session_id') or [''])[0])
                        elif parts[4]=='sessions':value=service.sessions(parts[2],(query.get('snapshot_id') or [None])[0])
                        else:raise ValueError('study_unknown_action')
                        self._send_json(200,value);return
                    if len(parts)==5 and parts[3:]==['explanations','state']:
                        self._send_json(200,app.store.tasks.explanations.state(parts[2],(query.get('snapshot_id') or [None])[0]));return
                    suffix='/'.join(parts[3:]);query_string=urllib.parse.urlsplit(self.path).query
                    route='/api/reader/'+suffix+('?' + query_string if query_string else '')
                    from translator.observer import READER_BUILD
                    self._send_json(200,app.readers.reader_view(parts[2],route,READER_BUILD));return
                if parts==['api','branches','sources']:
                    self._send_json(200,app.readers.sources_view());return
                if parts==['api','branches','compare']:
                    left=(query.get('left') or [''])[0];right=(query.get('right') or [''])[0]
                    self._send_json(200,compare_branches(app.anchor_branches,left,right));return
                if len(parts)==4 and parts[:3]==['api','branches','builds']:
                    self._send_json(200,app.anchor_branches.get(parts[3]));return
                if parts == ['api', 'dsh', 'catalog']:
                    self._send_json(200, dsh_catalog_snapshot())
                    return
                if parts == ['api', 'hosts']:
                    with app.store.lock:
                        rows = app.store.tasks.db.execute('SELECT data FROM hosts ORDER BY rowid DESC').fetchall()
                        self._send_json(200, {'hosts': [json.loads(r['data']) for r in rows]})
                    return
                if parts == ['api', 'tasks']:
                    q = lambda name, default: (query.get(name) or [default])[0]
                    rows = app.store.tasks.list_tasks(q('host_key', None), q('limit', '50'), q('offset', '0'), brief=True)
                    self._send_json(200, {'tasks': rows, 'next_offset': int(q('offset', '0'))+len(rows) if len(rows)==min(int(q('limit', '50')),100) else None})
                    return
                if parts == ['api', 'task-migration']:
                    self._send_json(200, app.store.tasks.migration_report()); return
                if len(parts)==3 and parts[:2]==['api','operations']:
                    self._send_json(200, app.store.tasks.operation(parts[2])); return
                if len(parts)==3 and parts[:2]==['api','continuations']:
                    self._send_json(200, get_build(app.store, parts[2])); return
                if len(parts)==3 and parts[:2]==['api','tasks']:
                    self._send_json(200, {'task':app.store.get_session(parts[2])}); return
                if len(parts)==4 and parts[:2]==['api','tasks'] and parts[3]=='export':
                    self._send_json(200, app.store.tasks.export(parts[2])); return
                if len(parts)==4 and parts[:2]==['api','tasks'] and parts[3]=='control':
                    self._send_json(200,app.store.tasks.controls.state(parts[2]));return
                if len(parts)>=4 and parts[:2]==['api','tasks']:
                    rt=app.store.tasks;tid=parts[2];suffix='/'.join(parts[3:])
                    if suffix=='contracts':
                        self._send_json(200,rt.contracts.get(tid));return
                    if suffix=='reader-links':
                        from translator.observer import READER_BUILD
                        self._send_json(200,app.readers.reader_links(tid,READER_BUILD));return
                    if suffix=='verification/receipts':
                        self._send_json(200,rt.verification.list(tid));return
                    if suffix=='delivery-matrix':
                        self._send_json(200,project_delivery(rt,tid));return
                    if suffix=='assistant':
                        self._send_json(200,rt.assistant.state(tid));return
                    if suffix=='decision-sources':
                        self._send_json(200,rt.decisions.sources(tid));return
                    if suffix=='architecture-cards':
                        self._send_json(200,rt.reviews.architecture(tid));return
                    if suffix=='code-review/catalog':
                        self._send_json(200,rt.reviews.catalog(tid));return
                    if len(parts)==5 and parts[3]=='review-contexts':
                        value=rt.reviews.load(tid,parts[4])
                        self._send_json(200,dict(context=rt.reviews.public(value),validity=rt.reviews.status(tid,parts[4])));return
                    if len(parts)==6 and parts[3:5]==['assistant','jobs']:
                        self._send_json(200,rt.assistant.public(rt.assistant.job(tid,parts[5])));return
                    if len(parts)==5 and parts[3]=='decision-contexts':
                        context=rt.decisions.load(tid,parts[4])
                        self._send_json(200,dict(context=rt.decisions.public(context),validity=rt.decisions.status(tid,parts[4])));return
                if len(parts)==4 and parts[:2]==['api','hosts'] and parts[3]=='binding':
                    self._send_json(200, app.store.tasks.binding(parts[2])); return
                if len(parts)==4 and parts[:2]==['api','hosts'] and parts[3]=='events':
                    host=parts[2]; app.store.tasks.data('hosts',host)
                    after=int(self.headers.get('Last-Event-ID') or (query.get('after') or ['0'])[0])
                    self.send_response(200); self.send_header('Content-Type','text/event-stream')
                    self.send_header('Cache-Control','no-store'); self.send_header('Connection','close'); self.end_headers()
                    self.close_connection=True
                    deadline=time.monotonic()+25; first=True
                    while time.monotonic()<deadline and not app.closing.is_set():
                        events=app.store.tasks.events(host,after)
                        if events or first:
                            if events: after=events[-1]['seq']
                            payload=json.dumps(app.store.tasks.binding(host),ensure_ascii=False)
                            raw='id: %d\ndata: %s\n\n'%(after,payload); first=False
                        else: raw=': heartbeat\n\n'
                        try:
                            self.wfile.write(raw.encode('utf-8')); self.wfile.flush()
                        except (BrokenPipeError,ConnectionResetError,OSError): return
                        app.closing.wait(.5)
                    return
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
                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "workflow":
                    self._send_json(200, {"workflow": app.store.planning.get(parts[2])})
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
                self._send_json(exc.status if isinstance(exc,ContractError) else 409 if isinstance(exc,BranchConflict) else 400, {"error": str(exc)})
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
            parts = [p for p in path.strip("/").split("/") if p]
            try:
                if len(parts) == 3 and parts[:2] == ["api", "tasks"]:
                    raise ValueError('legacy_delete_disabled_use_fenced_POST_delete')
                self._send_json(404, {"error": f"not found: {path}"})
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(409 if isinstance(exc,BranchConflict) else 400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc(file=sys.stderr)
                self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

        def _trace_ui_route(self, method, path):
            with app.trace_ui_lock:
                if app.trace_ui is None:app.trace_ui=TraceUIService(app.server_url,app.store.data_dir/'trace-ui')
            from trace_ui import dispatch
            headers={k:self.headers[k] for k in ('Authorization','X-HLB-Token') if k in self.headers}
            try:
                body=None
                if method=='POST':body=self._read_json_body()
                value,ctype=dispatch(app.trace_ui,method,path,body,headers)
                if ctype=='application/zip':
                    self.send_response(200);self.send_header('Content-Type',ctype);self.send_header('Content-Disposition','attachment; filename="humanloop-family.zip"');self.send_header('Content-Length',str(len(value)));self.end_headers();self.wfile.write(value)
                else:self._send_json(200,value)
            except (ValueError,KeyError) as exc:self._send_json(400,{'error':str(exc)})
            except Exception as exc:self._send_json(502,{'error':type(exc).__name__+': trace service unavailable'})

        # ---------- POST ----------

        def do_POST(self) -> None:
            path, query = self._parsed()
            if not self._require_auth(query):
                return

            if path == "/mcp":
                self._handle_mcp_post(query)
                return

            if path.startswith('/api/trace-ui/'):
                self._trace_ui_route('POST',path);return

            try:
                body = self._read_json_body()
                if not isinstance(body, dict):
                    raise ValueError("JSON body must be an object")
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(409 if isinstance(exc,BranchConflict) else 400, {"error": str(exc)})
                return

            parts = [p for p in path.strip("/").split("/") if p]
            try:
                if len(parts)==5 and parts[:2]==['api','readers'] and parts[3]=='explanations':
                    service=app.store.tasks.explanations
                    if parts[4]=='context':result=service.prepare(parts[2],body)
                    elif parts[4] in ('jobs','cancel'):result=service.change(parts[2],parts[4],body)
                    else:raise ValueError('explanation_unknown_action')
                    self._send_json(200,result);return
                if len(parts)==5 and parts[:2]==['api','readers'] and parts[3]=='study':
                    service=app.store.tasks.study
                    if parts[4]=='sessions':result=service.create(parts[2],body)
                    elif parts[4]=='delete':result=service.delete(parts[2],body)
                    else:result=service.change(parts[2],parts[4],body)
                    self._send_json(200,result);return
                if parts == ['api', 'dsh', 'attach']:
                    ext_id = body.get('external_session_id')
                    item = next((x for x in dsh_catalog_snapshot().get('sessions', []) if x.get('id') == ext_id), None)
                    if not item:
                        raise ValueError('session not found in current user catalog')
                    mode = body.get('mode', 'card')
                    if mode not in ('card', 'off', 'auto_step'):
                        raise ValueError('invalid breakpoint mode')
                    with app.store.lock:
                        rows = app.store.tasks.db.execute('SELECT data FROM hosts').fetchall()
                        reused = any(
                            (json.loads(r['data']).get('external_session_id') == item['id']
                             and json.loads(r['data']).get('namespace') == 'desktop')
                            for r in rows
                        )
                    host = app.store.tasks.register(
                        item['id'],
                        'desktop',
                        item.get('workspace_dir'),
                        item.get('title'),
                    )
                    self._send_json(200, {
                        'host': host,
                        'reused': reused,
                        'catalog_session': item,
                        'instruction': '宿主已收录，尚未创建任务。需要观测时新建任务；接入确认后正常发送需求即可。',
                    })
                    return
                if parts==['api','hosts']:
                    h=app.store.tasks.register(body.get('external_session_id'),body.get('namespace','desktop'),body.get('workspace_dir'),body.get('title'))
                    self._send_json(200, {'host':h}); return
                if parts==['api','task-migration']:
                    self._send_json(200,app.store.tasks.migrate(body.get('session_ids'),body.get('request_id')));return
                if parts==['api','branches','preview']:
                    allowed={'source_id','anchor_id','guidance','include_postscript','postscript_snapshot_id','mode'}
                    if not isinstance(body,dict) or set(body)-allowed or not {'source_id','anchor_id'}<=set(body):raise BranchConflict('invalid_branch_preview_fields')
                    prepared=app.readers.read(**body)
                    self._send_json(200,dict(source_id=body['source_id'],brief=prepared['brief']));return
                if parts==['api','branches','from-anchor']:
                    result=app.anchor_branches.create(body)
                    self._send_json(409 if result['status']=='failed' else 202 if result['status']=='preparing' else 201,result);return
                if parts==['api','tasks']:
                    r=app.store.tasks.create(body.get('host_key'),body.get('title'),body.get('objective'),body.get('request_id'),body.get('expected_binding_revision'),body.get('max_steps',5),body.get('activate',True),body.get('launch',False))
                    self._send_json(201,r); return
                if len(parts)==4 and parts[:2]==['api','tasks'] and parts[3]=='bind-host':
                    self._send_json(200,app.store.tasks.bind_branch(parts[2],body.get('host_key'),body.get('request_id'),body.get('expected_binding_revision')));return
                if len(parts)==4 and parts[:2]==['api','tasks'] and parts[3]=='actions':
                    r=app.store.tasks.operator_action(parts[2],body)
                    self._send_json(200,r); return
                if len(parts)==4 and parts[:2]==['api','tasks'] and parts[3]=='control':
                    self._send_json(200,app.store.tasks.controls.apply(parts[2],body));return
                if len(parts)==4 and parts[:2]==['api','tasks'] and parts[3]=='decision-contexts':
                    self._send_json(200,app.store.tasks.decisions.prepare(parts[2],body));return
                if len(parts)==4 and parts[:2]==['api','tasks'] and parts[3]=='architecture-cards':
                    self._send_json(200,app.store.tasks.reviews.save_architecture(parts[2],body));return
                if len(parts)==4 and parts[:2]==['api','tasks'] and parts[3]=='review-contexts':
                    self._send_json(200,app.store.tasks.reviews.prepare(parts[2],body));return
                if len(parts)>=5 and parts[:2]==['api','tasks']:
                    rt=app.store.tasks;tid=parts[2];group=parts[3];action=parts[4]
                    if len(parts)==5 and group=='contracts' and action in ('drafts','confirm','revoke'):
                        self._send_json(200,rt.contracts.mutate(tid,action,body));return
                    if len(parts)==5 and group=='verification' and action=='prepare':
                        self._send_json(200,rt.verification.prepare(tid,body));return
                    if len(parts)==5 and group=='verification' and action=='observe':
                        self._send_json(200,rt.verification.observe(tid,body));return
                    if len(parts)==5 and group=='assistant' and action in ('settings','jobs','answers'):
                        self._send_json(200,rt.assistant.change(tid,action,body));return
                    if len(parts)==7 and group=='assistant' and action=='jobs' and parts[6]=='cancel':
                        if body.get('job_id',parts[5])!=parts[5]:raise ContractError('assistant.job_id_conflict',409)
                        self._send_json(200,rt.assistant.change(tid,'cancel',dict(body,job_id=parts[5])));return
                if len(parts)==4 and parts[:2]==['api','tasks'] and parts[3]=='delete':
                    r=app.store.tasks.operator_delete(parts[2],body)
                    self._send_json(200,r); return
                if len(parts)==4 and parts[:2]==['api','hosts'] and parts[3]=='ack':
                    r=app.store.tasks.acknowledge(parts[2],body.get('revision'),body.get('busy'),body.get('runtime_id'))
                    self._send_json(200,r); return
                if parts==['api','runtime','delivery']:
                    self._send_json(200,app.store.tasks.delivery(body.get('host_key'),body.get('runtime_id'),body.get('delivery_id'),body.get('status'),body.get('error')));return
                if parts==['api','runtime','pre']:
                    self._send_json(200,app.store.tasks.pre(body)); return
                if parts==['api','runtime','post']:
                    self._send_json(200,app.store.tasks.post(body)); return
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

                if len(parts) == 5 and parts[:2] == ["api", "sessions"] and parts[3] == "workflow":
                    sid, op = parts[2], parts[4]
                    if op in ('configure','decide') and app.store.tasks.is_task(sid):
                        self._send_json(200,app.store.tasks.operator_workflow(sid,op,body));return
                    if op!='progress' or body.get('active_step_ids') is not None or body.get('ack_ids'):
                        app.store.tasks.assert_control(sid,body.get('run_id'),body.get('epoch'),require_fence=True)
                    if op == "configure":
                        result = app.store.planning.configure(sid, body.get("max_steps", 5), body.get("discovery_budget", 5))
                    elif op == "plan":
                        result = app.store.planning.plan(sid, body.get("steps"), body.get("base_revision"), body.get("next_window", False), body.get("reason", ""))
                    elif op == "progress":
                        result = app.store.planning.progress(sid, body.get("plan_revision"), body.get("active_step_ids"), body.get("ack_ids"))
                    elif op == "checkpoint":
                        cid = app.store.planning.checkpoint(sid, body.get("plan_revision"), body.get("updates"), body.get("active_step_ids"), title=body.get("title") or "阶段打卡", problem=body.get("problem") or "进展汇报", plan=body.get("plan") or "继续执行")
                        result = {"checkpoint_id": cid, "workflow": app.store.planning.get(sid)}
                    elif op == "decide":
                        with app.store.tasks.tx():
                            prior_decision=body.get('decision_id') in (app.store.planning.get(sid) or {}).get('decisions',{})
                            had_waiter = app.store.has_active_waiter(sid, str(body.get("checkpoint_id") or ""))
                            result = app.store.planning.decide(sid, body.get("checkpoint_id"), body.get("plan_revision"), body.get("action"), body.get("decision_id"), body.get("one_shot", ""), body.get("persistent"), body.get("revoke"))
                            key='decision:'+sid+':'+str(body.get('decision_id'))
                            if prior_decision:
                                prior=app.store.tasks.db.execute('SELECT data FROM deliveries WHERE request_id=?',(key,)).fetchone()
                                wakeup=json.loads(prior['data']) if prior else None
                            else:wakeup = app.store.tasks.maybe_wakeup_after_decision(sid, body.get("checkpoint_id"), body.get("action"), had_active_waiter=had_waiter, request_id=key)
                        if wakeup:
                            result = dict(result, wakeup_delivery=wakeup)
                    else:
                        raise ValueError("unknown workflow operation")
                    self._send_json(200, result)
                    return
                if len(parts)==4 and parts[:2]==['api','sessions'] and parts[3] in ('pause','mode'):
                    app.store.tasks.assert_control(parts[2],body.get('run_id'),body.get('epoch'),require_fence=True)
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
                    if app.store.tasks.is_task(sid):
                        control=dict(body,action='pause')
                        control.pop('reason',None)
                        self._send_json(200,app.store.tasks.controls.apply(sid,control));return
                    meta = app.store.request_manual_pause(sid, reason=str(body.get("reason") or "操作员手动下断点"))
                    self._send_json(200, {"session": meta})
                    return

                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "mode":
                    sid = parts[2]
                    if app.store.tasks.is_task(sid):raise ValueError('managed_task_legacy_mode_disabled_use_fenced_controls')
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
                    if app.store.tasks.is_task(sid):raise ValueError('managed_task_requires_workflow_decision')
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
                        request_id=body.get('request_id'),
                        guidance_ids=body.get('guidance_ids'),
                        relation_type=body.get('relation_type', 'continuation'),
                        reason=body.get('reason', ''),
                    )
                    self._send_json(202 if res['status']=='preparing' else 409 if res['status']=='failed' else 201, res)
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
                self._send_json(exc.status if isinstance(exc,ContractError) else 409 if isinstance(exc,BranchConflict) else 400, {"error": str(exc)})
            except BuildFailure as exc:
                self._send_json(409, {'error': str(exc), 'operation': exc.operation})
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
        port: int = 8777,
        data_dir: Path | str = Path(__file__).resolve().parent / ".runtime",
        auth_enabled: bool = True,
        auth_token: Optional[str] = None,
        keepalive_interval: float = 15.0,
        extra_humanloop_prefixes: tuple[str, ...] = (),
        reader_sources=None,
    ) -> None:
        self.app = BridgeApp(
            data_dir,
            auth_enabled=auth_enabled,
            auth_token=auth_token,
            keepalive_interval=keepalive_interval,
            extra_humanloop_prefixes=extra_humanloop_prefixes,
            reader_sources=reader_sources,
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
        self.app.closing.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3)


def main() -> int:
    parser = argparse.ArgumentParser(description="HumanLoop Bridge Server")
    parser.add_argument("--host", default=os.environ.get("HLB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("HLB_PORT", "8777")))
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("HLB_DATA_DIR", str(Path(__file__).resolve().parent / ".runtime")),
    )
    parser.add_argument("--no-auth", action="store_true", help="Disable X-HLB-Token authentication")
    parser.add_argument("--token", default=os.environ.get("HLB_TOKEN"))
    parser.add_argument("--keepalive-interval", type=float, default=15.0)
    parser.add_argument('--reader-sources-config',help='Private server-owned JSON mapping source IDs to persistent reader paths; never sent by browser')
    args = parser.parse_args()

    srv = BridgeServer(
        host=args.host,
        port=args.port,
        data_dir=args.data_dir,
        auth_enabled=not args.no_auth,
        auth_token=args.token,
        keepalive_interval=args.keepalive_interval,
        reader_sources=load_reader_sources(args.data_dir,args.reader_sources_config),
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
