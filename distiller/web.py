"""Independent loopback three-column inspector. No live agent, no model calls."""
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from dsh_replay.store import Tape
from dsh_replay.driver import Driver
from .adapter import ReplayConsumer
from .packet import build_input
from .signals import wire
from .compression import project


class ReviewWeb:
    def __init__(self, tape_path, port=0):
        self.tape = Tape(tape_path, threaded=True)
        self.driver = Driver(self.tape)
        self.consumer = ReplayConsumer(self.driver)
        self.lock, self.stop = threading.RLock(), threading.Event()
        self.revision, self.failure = 0, None
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body, kind="application/json; charset=utf-8"):
                raw = body if isinstance(body, bytes) else wire(body).encode("utf-8")
                self.send_response(code)
                for k, v in {"Content-Type": kind, "Content-Length": str(len(raw)), "Cache-Control": "no-store",
                             "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
                             "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"}.items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def route(self):
                if self.headers.get("Host") != app.authority or self.headers.get("Origin", app.origin) != app.origin:
                    self.reply(403, dict(error="unexpected Host or Origin"))
                    return None
                url = urlsplit(self.path)
                if not url.path.startswith(app.base_path):
                    self.reply(404, dict(error="not found"))
                    return None
                return url.path[len(app.base_path):], parse_qs(url.query)

            def do_GET(self):
                parsed = self.route()
                if parsed is None:
                    return
                name, query = parsed
                if name in ("", "review.js", "review.css"):
                    asset = "review.html" if not name else name
                    kind = "text/html; charset=utf-8" if not name else "text/javascript; charset=utf-8" if name.endswith(".js") else "text/css; charset=utf-8"
                    self.reply(200, Path(__file__).with_name(asset).read_bytes(), kind)
                    return
                try:
                    with app.lock:
                        if name == "status":
                            self.reply(200, app.status())
                            return
                        generation = int(query.get("generation", [""])[0])
                        if generation != app.driver.generation:
                            self.reply(409, dict(error="stale replay generation"))
                            return
                        if name == "event":
                            seq = int(query.get("seq", [""])[0])
                            if seq > app.driver.cursor or seq < app.tape.first:
                                self.reply(409, dict(error="event is outside delivered prefix"))
                            else:
                                self.reply(200, app.tape.envelope(seq))
                        elif name == "block":
                            ident = query.get("id", [""])[0]
                            block = next((b for b in project(app.consumer.engine) if b["id"] == ident), None)
                            self.reply(200 if block else 404, block or dict(error="unknown block"))
                        elif name == "packet":
                            after = int(query["after"][0]) if "after" in query else None
                            packet, budget = build_input(app.consumer.engine, after)
                            self.reply(200, dict(packet=packet, budget=budget))
                        else:
                            self.reply(404, dict(error="not found"))
                except (ValueError, KeyError, TypeError) as exc:
                    self.reply(400, dict(error=str(exc)))

            def do_POST(self):
                parsed = self.route()
                if parsed is None:
                    return
                if parsed[0] != "action":
                    self.reply(404, dict(error="not found"))
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 4096:
                        raise ValueError("invalid body size")
                    data = json.loads(self.rfile.read(size).decode("utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("action must be an object")
                    with app.lock:
                        app.action(data)
                        self.reply(200, app.status())
                except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                    self.reply(400, dict(error=str(exc)))

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except BaseException:
            self.tape.close()
            raise
        self.authority = "127.0.0.1:%d" % self.server.server_address[1]
        self.origin = "http://" + self.authority
        self.base_path = "/_distill/" + secrets.token_urlsafe(32) + "/"
        self.url = self.origin + self.base_path
        self.worker = threading.Thread(target=self._tick, daemon=True)
        self.worker.start()

    def action(self, data):
        command, d = data.get("command"), self.driver
        if command == "seek":
            self.consumer.rebuild_to(data["seq"])
            self.failure = None
        elif command in ("next", "step"):
            d.pause()
            d.next_event() if command == "next" else d.next_step()
        elif command == "play":
            d.play()
        elif command == "pause":
            d.pause()
        elif command == "speed":
            d.set_speed(data["speed"])
        elif command == "mode" and data.get("mode") in ("original", "compressed"):
            d.pause()
            d.mode, d._due, d._remaining = data["mode"], None, None
        else:
            raise ValueError("unknown action")
        self.revision += 1

    def _tick(self):
        while not self.stop.wait(0.02):
            try:
                with self.lock:
                    if self.driver.poll(limit=40):
                        self.revision += 1
            except Exception as exc:
                with self.lock:
                    self.failure = str(exc)
                    self.driver.pause()
                    self.revision += 1

    def status(self):
        e, d = self.consumer.engine, self.driver
        blocks = [dict(id=b["id"], title=b["title"], state=b["state"], revision=b["revision"], seq_range=b["seq_range"], events=len(b["owned_event_ids"])) for b in project(e)]
        rows = self.tape.db.execute("SELECT seq,kind,length FROM events WHERE seq<=? ORDER BY seq DESC LIMIT 60", (d.cursor,)).fetchall()
        return dict(revision=self.revision, cursor=d.cursor, first_seq=self.tape.first, last_seq=self.tape.last,
                    generation=d.generation, playing=d.running, mode=d.mode, speed=d.speed, failure=self.failure,
                    events=[dict(r) for r in rows], blocks=blocks[-40:], total_blocks=len(blocks), raw_events=len(e.evidence),
                    pending_calls=sum(a["state"] == "pending" for a in e.actions.values()),
                    unresolved_issues=sum(i["state"] == "unresolved" for i in e.issues.values()), api_calls=0,
                    gaps=self.tape.manifest["gaps"] if d.cursor == self.tape.last else [],
                    prior_state_unknown=self.tape.manifest["prior_state_unknown"])

    def close(self):
        self.stop.set()
        self.worker.join(timeout=3)
        self.server.server_close()
        self.consumer.dispose()
        self.tape.close()


def run_server(tape_path, port=0):
    app = ReviewWeb(tape_path, port)
    print(json.dumps(dict(url=app.url, starts_paused=True, api_calls=0, production_untouched=True)), flush=True)
    try:
        app.server.serve_forever(poll_interval=0.2)
    finally:
        app.close()
