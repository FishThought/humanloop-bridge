# -*- coding: utf-8 -*-
"""Independent loopback viewer; no connection to a live dsh or bridge server."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import threading
from urllib.parse import urlsplit, parse_qs

from .driver import Driver
from .store import Tape, encode


class ReplayWeb:
    def __init__(self, tape_path, port=8781):
        self.tape = Tape(tape_path, threaded=True)
        if self.tape.last > 2**53 - 1:
            self.tape.close()
            raise ValueError("viewer seq exceeds JavaScript integer precision; use Python/CLI replay")
        self.driver = Driver(self.tape)
        self.lock, self.stop = threading.RLock(), threading.Event()
        self.revision, self.failure = 0, None
        self.token = secrets.token_urlsafe(32)
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "HumanLoopReplay/1"

            def log_message(self, *args):
                pass  # Access paths contain the local capability token.

            def reply(self, code, body, content_type="application/json; charset=utf-8"):
                if not isinstance(body, bytes):
                    body = encode(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def route(self):
                # Reject DNS rebinding and requests not addressed to this exact listener.
                if self.headers.get("Host") != app.authority:
                    self.reply(403, dict(error="unexpected Host"))
                    return None
                origin = self.headers.get("Origin")
                if origin is not None and origin != app.origin:
                    self.reply(403, dict(error="cross-origin request rejected"))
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
                assets = {"": ("viewer.html", "text/html; charset=utf-8"),
                          "viewer.css": ("viewer.css", "text/css; charset=utf-8"),
                          "viewer.js": ("viewer.js", "text/javascript; charset=utf-8")}
                if name in assets:
                    path, kind = assets[name]
                    self.reply(200, Path(__file__).with_name(path).read_bytes(), kind)
                    return
                try:
                    with app.lock:
                        if name == "status":
                            self.reply(200, app.status())
                        elif name == "event":
                            seq = int(query.get("seq", [""])[0])
                            generation = int(query.get("generation", [""])[0])
                            if not app.driver.is_current(generation, seq):
                                self.reply(409, dict(error="event is outside the current delivered prefix"))
                            else:
                                self.reply(200, dict(revision=app.revision, generation=generation,
                                                     envelope=app.tape.envelope(seq)))
                        else:
                            self.reply(404, dict(error="not found"))
                except (ValueError, TypeError, KeyError) as exc:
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
                    if not 0 < size <= 8192:
                        raise ValueError("invalid body size")
                    data = json.loads(self.rfile.read(size).decode("utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("action must be an object")
                    with app.lock:
                        app.action(data)
                        self.reply(200, app.status())
                except (ValueError, TypeError, KeyError, UnicodeError) as exc:
                    self.reply(400, dict(error=str(exc)))

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except BaseException:
            self.tape.close()
            raise
        self.authority = "127.0.0.1:%d" % self.server.server_address[1]
        self.origin = "http://" + self.authority
        self.base_path = "/_replay/" + self.token + "/"
        self.url = self.origin + self.base_path
        self.worker = threading.Thread(target=self._tick, name="raw-replay-clock", daemon=True)
        self.worker.start()

    def _tick(self):
        while not self.stop.wait(0.01):
            try:
                with self.lock:
                    if self.driver.poll(limit=100):
                        self.revision += 1
            except Exception as exc:
                with self.lock:
                    self.driver.pause()
                    self.failure = str(exc)
                    self.revision += 1

    def action(self, data):
        d, command = self.driver, data.get("command")
        if command == "play":
            d.play()
        elif command == "pause":
            d.pause()
        elif command == "next":
            d.pause()
            d.next_event()
        elif command == "step":
            d.pause()
            d.next_step()
        elif command == "seek":
            d.seek(data["seq"])
        elif command == "seek_time":
            d.seek_time(data["time_ms"])
        elif command == "speed":
            d.set_speed(data["speed"])
        elif command == "mode":
            mode = data.get("mode")
            if mode not in ("original", "compressed"):
                raise ValueError("viewer mode must be original or compressed")
            d.pause()
            d.mode, d._due, d._remaining = mode, None, None
        else:
            raise ValueError("unknown action")
        self.revision += 1

    def status(self):
        d, m = self.driver, self.tape.manifest
        rows = self.tape.db.execute(
            "SELECT seq,time_ms,kind,turn_key,step_key,length FROM events WHERE seq<=? ORDER BY seq DESC LIMIT 120",
            (d.cursor,)).fetchall()
        return dict(revision=self.revision, cursor=d.cursor, generation=d.generation,
                    first_seq=self.tape.first, last_seq=self.tape.last, total=m["records"],
                    playing=d.running, mode=d.mode, speed=d.speed, source_status=m["status"],
                    prior_state_unknown=m["prior_state_unknown"], failure=self.failure,
                    time_seek_available=m["time_monotonic"] and not m["missing_times"],
                    state=d.state, timing_anomalies=d.timing_anomalies,
                    events=[dict(row) for row in rows],
                    source_gaps=m["gaps"] if d.cursor == self.tape.last else [],
                    terminal=d.cursor == self.tape.last)

    def close(self):
        self.stop.set()
        self.worker.join(timeout=3)
        self.server.server_close()
        self.tape.close()


def run_server(tape_path, port=8781):
    app = ReplayWeb(tape_path, port)
    print(json.dumps(dict(url=app.url, starts_paused=True, api_calls=0, bridge_port_8777_untouched=True)), flush=True)
    try:
        app.server.serve_forever(poll_interval=0.2)
    finally:
        app.close()
