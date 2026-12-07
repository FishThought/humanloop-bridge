# -*- coding: utf-8 -*-
import copy
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from dsh_replay.store import Tape, build, encode, digest
from dsh_replay.driver import Driver


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


def event(seq, kind, time_ms=None, **data):
    return dict(seq=seq, type=kind, time=1000 + seq * 100 if time_ms is None else time_ms, data=data)


def fixture():
    return [dict(type="session", id="synthetic", version=4),
            event(0, "turn/start", turn=1), event(1, "step/start", turn=1, step=1),
            dict(event(2, "assistant/message", message=dict(role="assistant", content=[dict(type="reasoning", text=" " )])), surfaceOp="append"),
            event(3, "tool/call", callId="a", name="pwsh", arguments=dict(command="DO_NOT_EXECUTE")),
            event(4, "tool/call", callId="b", name="read", arguments=dict(path="a.py")),
            event(5, "job/registered", jobId="j", toolCall=dict(callId="a")),
            dict(event(6, "tool/result", message=dict(toolCallId="b", isError=False, content="b result")), surfaceOp="append"),
            event(7, "todo/write", todos=[dict(id="todo1", content="inspect", status="pending")]),
            event(8, "step/end", turn=1, step=1),
            event(9, "step/start", turn=1, step=2),
            event(10, "job/settled", jobId="j", status="failed"),
            event(11, "tool/result", message=dict(toolCallId="a", isError=True, content="x" * 8000 + "TAIL_ERROR"),
                  meta=dict(diffs=[dict(path="file.py", oldText="before", newText="after")])),
            event(12, "turn/end", turn=1)]


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.records = fixture()
        self.serial = 0

    def make(self, records=None, interval=3, raw=None):
        self.serial += 1
        source = self.root / ("source%d.jsonl" % self.serial)
        source.write_bytes(raw if raw is not None else b"".join((encode(e) + "\n").encode("utf-8") for e in (self.records if records is None else records)))
        target = self.root / ("tape%d" % self.serial)
        build(source, target, checkpoint_every=interval)
        return source, target

    def driver(self, tape, **kwargs):
        t = Tape(tape)
        self.addCleanup(t.close)
        c = Clock()
        return Driver(t, clock=c, sleeper=c.sleep, **kwargs), c

    def test_original_bytes_frozen_and_not_modified(self):
        src, root = self.make()
        self.assertEqual(src.read_bytes(), (root / "events.jsonl").read_bytes())
        self.assertEqual(src.read_bytes(), (root / "source.jsonl").read_bytes())

    def test_long_tail_diff_and_unknown_fields_not_clipped(self):
        rows = fixture()
        rows[12]["vendor"] = dict(future="value")
        _, root = self.make(rows)
        with Tape(root) as t:
            value = t.event(11)
            self.assertTrue(value["data"]["message"]["content"].endswith("TAIL_ERROR"))
            self.assertEqual(value["data"]["meta"]["diffs"][0]["newText"], "after")
            self.assertEqual(value["vendor"], dict(future="value"))

    def test_header_not_an_event_and_zero_initial_cursor(self):
        _, root = self.make()
        with Tape(root) as t:
            self.assertEqual((t.first, t.last), (0, 12))
            self.assertIsNone(t.state_at(-1)["as_of_seq"])
            self.assertFalse(t.state_at(-1)["prior_state_unknown"])

    def test_slice_prior_state_unknown(self):
        _, root = self.make([event(100, "tool/result", callId="old")])
        with Tape(root) as t:
            self.assertTrue(t.state_at(100)["prior_state_unknown"])

    def test_every_checkpoint_matches_linear(self):
        _, root = self.make()
        with Tape(root) as t:
            for seq in range(-1, t.last + 1):
                self.assertEqual(t.state_at(seq), t.state_at(seq, checkpoints=False))

    def test_pending_and_late_return_no_future_leak(self):
        _, root = self.make()
        with Tape(root) as t:
            state = t.state_at(8)
            self.assertEqual(state["calls"]["a"]["state"], "pending")
            self.assertEqual(state["calls"]["a"]["result_seqs"], [])
            self.assertEqual(state["calls"]["b"]["state"], "returned")
            self.assertEqual(t.state_at(11)["calls"]["a"]["state"], "returned")
            self.assertNotIn("TAIL_ERROR", encode(state))

    def test_jobs_do_not_settle_early(self):
        _, root = self.make()
        with Tape(root) as t:
            self.assertEqual(t.state_at(9)["jobs"]["j"]["state"], "pending")
            self.assertEqual(t.state_at(10)["jobs"]["j"]["state"], "settled")

    def test_duplicate_call_id_is_ambiguous(self):
        rows = [event(0, "tool/call", callId="x"), event(1, "tool/call", callId="x"),
                event(2, "tool/result", callId="x")]
        _, root = self.make(rows)
        with Tape(root) as t:
            self.assertEqual(t.state_at(2)["calls"]["x"]["state"], "ambiguous")

    def test_missing_id_never_associated_by_proximity(self):
        _, root = self.make([event(0, "tool/call"), event(1, "tool/result")])
        with Tape(root) as t:
            s = t.state_at(1)
            self.assertEqual(s["calls"], {})
            self.assertEqual(s["anonymous_calls"], [0])
            self.assertEqual(s["unmatched_results"], [1])

    def test_result_before_call_not_retroactively_fixed(self):
        _, root = self.make([event(0, "tool/result", callId="x"), event(1, "tool/call", callId="x")])
        with Tape(root) as t:
            self.assertEqual(t.state_at(0)["calls"]["x"]["state"], "unmatched")
            self.assertEqual(t.state_at(1)["calls"]["x"]["state"], "ambiguous")

    def test_todo_request_not_committed_state(self):
        _, root = self.make([event(0, "tool/call", name="todo_write", arguments=dict(todos=[1])),
                             event(1, "todo/write", todos=[dict(text="actual", extra="kept")])])
        with Tape(root) as t:
            self.assertIsNone(t.state_at(0)["todos"])
            self.assertEqual(t.state_at(1)["todos"]["data"]["todos"][0]["extra"], "kept")

    def test_surface_unknown_operation_not_fake_append(self):
        rows = [dict(event(0, "user/message", content="one"), surfaceOp="append"),
                dict(event(1, "user/message", content="two"), surfaceOp=dict(replace="x"))]
        _, root = self.make(rows)
        with Tape(root) as t:
            s = t.state_at(1)
            self.assertEqual(s["messages"], [0])
            self.assertEqual(s["projection_gaps"][0]["seq"], 1)
            self.assertEqual(t.event(1)["surfaceOp"], dict(replace="x"))

    def test_same_timestamp_seek_uses_last_sequence(self):
        _, root = self.make([event(0, "a", 10), event(1, "b", 10), event(2, "c", 11)])
        with Tape(root) as t:
            self.assertEqual(t.seq_at_time(10), 1)
            self.assertEqual(t.seq_at_time(9), -1)

    def test_time_reversal_keeps_order_and_blocks_time_seek(self):
        _, root = self.make([event(0, "a", 20), event(1, "b", 10)])
        d, clock = self.driver(root)
        d.run()
        self.assertEqual(d.cursor, 1)
        self.assertEqual(len(d.timing_anomalies), 1)
        with self.assertRaises(ValueError):
            d.tape.seq_at_time(15)

    def test_missing_time_immediate_but_marked(self):
        row = event(0, "a")
        del row["time"]
        _, root = self.make([row, event(1, "b")])
        d, clock = self.driver(root)
        d.run()
        self.assertEqual(d.tape.manifest["missing_times"], 1)
        self.assertEqual(len(d.timing_anomalies), 1)
        with self.assertRaises(ValueError):
            d.tape.seq_at_time(2000)

    def test_seq_gap_replays_only_accepted_prefix(self):
        _, root = self.make([event(0, "a"), event(2, "b"), event(3, "c")])
        with Tape(root) as t:
            self.assertEqual(t.last, 0)
            self.assertEqual(t.manifest["status"], "complete_with_gaps")
            with self.assertRaises(ValueError):
                t.event(2)
        self.assertIn(b'"seq":3', (root / "events.jsonl").read_bytes())

    def test_duplicate_seq_stops(self):
        _, root = self.make([event(0, "a"), event(0, "b")])
        with Tape(root) as t:
            self.assertEqual(t.manifest["records"], 1)
            self.assertTrue(t.manifest["gaps"])

    def test_bad_json_not_skipped(self):
        raw = (encode(event(0, "a")) + "\n{bad\n" + encode(event(1, "b")) + "\n").encode()
        _, root = self.make(raw=raw)
        with Tape(root) as t:
            self.assertEqual(t.last, 0)
        self.assertEqual(raw, (root / "events.jsonl").read_bytes())

    def test_duplicate_json_keys_rejected(self):
        raw = (encode(event(0, "a")) + '\n{"seq":1,"seq":2,"type":"x"}\n').encode()
        _, root = self.make(raw=raw)
        with Tape(root) as t:
            self.assertEqual(t.last, 0)
            self.assertIn("duplicate JSON key", t.manifest["gaps"][0]["detail"])

    def test_corruption_hash_guard(self):
        _, root = self.make()
        with (root / "events.jsonl").open("ab") as f:
            f.write(b"bad")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            Tape(root)

    def test_index_corruption_guard(self):
        _, root = self.make()
        with (root / "replay.sqlite").open("ab") as f:
            f.write(b"bad")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            Tape(root)

    def test_new_output_required(self):
        src, root = self.make()
        with self.assertRaises(FileExistsError):
            build(src, root)

    def test_import_limits_and_empty_log(self):
        src, root = self.make()
        with self.assertRaises(ValueError):
            build(src, self.root / "small", max_source_bytes=1)
        with self.assertRaises(ValueError):
            build(src, self.root / "decoded-small", max_decoded_bytes=1)
        empty = self.root / "empty"
        empty.write_bytes(b"")
        with self.assertRaises(ValueError):
            build(empty, self.root / "empty-tape")

    def test_unsequenced_nonheader_rejected(self):
        with self.assertRaises(ValueError):
            self.make([dict(type="tool/call", data=dict(callId="x"))])

    def test_step_stops_at_step_end(self):
        _, root = self.make()
        d, _ = self.driver(root, mode="step")
        values = d.next_step()
        self.assertEqual(d.cursor, 8)
        self.assertEqual([e["native_seq"] for e in values], list(range(9)))

    def test_seek_increments_generation_and_doesnt_emit_future(self):
        _, root = self.make()
        d, _ = self.driver(root, mode="step")
        seen, resets = [], []
        d.subscribe(seen.append, resets.append)
        d.run(6)
        old = d.generation
        d.seek(2)
        self.assertFalse(d.is_current(old, 6))
        self.assertEqual(len(seen), 7)
        self.assertEqual(len(resets), 1)
        self.assertEqual(d.state["calls"], {})
        d.seek(10)
        self.assertEqual(len(seen), 7)
        self.assertFalse(d.is_current(d.generation, 11))

    def test_context_is_header_and_current_cut_only(self):
        _, root = self.make()
        d, _ = self.driver(root, mode="step")
        c = d.context()
        self.assertEqual(c["header"]["id"], "synthetic")
        self.assertNotIn("last_seq", c)
        self.assertNotIn("TAIL_ERROR", encode(c))
        c["header"]["id"] = "tampered"
        self.assertEqual(d.context()["header"]["id"], "synthetic")

    def test_pause_from_callback_keeps_next_interval(self):
        _, root = self.make([event(0, "a", 0), event(1, "b", 1000)])
        d, c = self.driver(root)
        d.subscribe(lambda e: d.pause())
        d.play()
        d.poll()
        self.assertFalse(d.running)
        d.play()
        self.assertEqual(d.poll(), [])
        c.sleep(1)
        self.assertEqual(len(d.poll()), 1)

    def test_subscriber_mutation_isolated(self):
        _, root = self.make()
        d, _ = self.driver(root, mode="step")
        seen = []
        d.subscribe(lambda e: e["payload"].update(seq=999))
        dispose = d.subscribe(seen.append)
        d.next_event()
        self.assertEqual(seen[0]["payload"]["seq"], 0)
        self.assertEqual(d.state["as_of_seq"], 0)
        dispose()
        d.next_event()
        self.assertEqual(len(seen), 1)

    def test_eof_pending_is_not_success(self):
        _, root = self.make([event(0, "tool/call", callId="x")])
        d, _ = self.driver(root, mode="step")
        d.run()
        self.assertIsNone(d.next_event())
        self.assertEqual(d.state["calls"]["x"]["state"], "pending")

    def test_original_clock_doesnt_cap_wait(self):
        _, root = self.make([event(0, "a", 0), event(1, "b", 10000)])
        d, c = self.driver(root)
        d.run()
        self.assertAlmostEqual(c(), 10)

    def test_compressed_clock_explicitly_caps_gap(self):
        _, root = self.make([event(0, "a", 0), event(1, "b", 10000)])
        d, c = self.driver(root, mode="compressed", speed=2, max_gap_ms=2000)
        d.run()
        self.assertAlmostEqual(c(), 1)

    def test_pause_resume_retains_remaining_gap_and_speed_change(self):
        _, root = self.make([event(0, "a", 0), event(1, "b", 1000)])
        d, c = self.driver(root)
        d.play()
        d.poll()
        c.sleep(0.25)
        d.pause()
        c.sleep(100)
        d.set_speed(3)
        d.play()
        self.assertEqual(d.poll(), [])
        c.sleep(0.25)
        self.assertEqual(len(d.poll()), 1)

    def test_speed_change_while_running(self):
        _, root = self.make([event(0, "a", 0), event(1, "b", 1000)])
        d, c = self.driver(root)
        d.play()
        d.poll()
        c.sleep(0.25)
        d.set_speed(3)
        c.sleep(0.25)
        self.assertEqual(len(d.poll()), 1)

    def test_backpressure_lag_no_drops(self):
        _, root = self.make([event(i, "a", i * 100) for i in range(5)])
        d, c = self.driver(root)
        seen = []
        def consume(e):
            seen.append(e)
            c.sleep(0.3)
        d.subscribe(consume)
        d.run()
        self.assertEqual([e["native_seq"] for e in seen], list(range(5)))
        self.assertGreater(seen[-1]["replay"]["scheduling_lateness_ms"], 0)

    def test_subscriber_failure_is_observable(self):
        _, root = self.make()
        d, _ = self.driver(root)
        def bad(e):
            raise RuntimeError("fixture consumer failure")
        d.subscribe(bad)
        with self.assertRaisesRegex(RuntimeError, "fixture consumer"):
            d.run()
        self.assertFalse(d.running)
        self.assertEqual(d.cursor, 0)
        self.assertEqual(d.consumer_errors[0]["seq"], 0)

    def test_invalid_speed_and_seek(self):
        _, root = self.make()
        d, _ = self.driver(root)
        for speed in (0, -1, float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                d.set_speed(speed)
        with self.assertRaises(ValueError):
            d.seek(999)
        self.assertEqual(d.cursor, -1)

    def test_cli_play_and_prefix_are_actual_raw_prefixes(self):
        _, root = self.make()
        result = subprocess.run([sys.executable, "-m", "dsh_replay", "play", str(root), "--mode", "step", "--through-seq", "3"], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([r["native_seq"] for r in rows], [0, 1, 2, 3])
        self.assertNotIn(b"TAIL_ERROR", result.stdout)
        exported = self.root / "exported"
        result = subprocess.run([sys.executable, "-m", "dsh_replay", "prefix", str(root), "--seq", "3", "--output", str(exported)], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((exported / "prefix.jsonl").read_bytes(), b"".join((root / "events.jsonl").read_bytes().splitlines(keepends=True)[:5]))

    @unittest.skipUnless(shutil.which("node"), "Node required for zstd")
    def test_zstd_multiframe_and_truncated_tail(self):
        data = fixture()
        source = self.root / "frames.jsonl"
        source.write_bytes(b"".join((encode(e) + "\n").encode() for e in data))
        packed = self.root / "frames.zstd"
        script = "const fs=require('fs'),z=require('zlib');let b=fs.readFileSync(process.argv[1]);fs.writeFileSync(process.argv[2],Buffer.concat(b.toString().split('\\n').filter(Boolean).map(x=>z.zstdCompressSync(Buffer.from(x+'\\n')))));"
        result = subprocess.run([shutil.which("node"), "-e", script, str(source), str(packed)], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        root = self.root / "z-tape"
        build(packed, root)
        self.assertEqual((root / "events.jsonl").read_bytes(), source.read_bytes())
        packed.write_bytes(packed.read_bytes()[:-3])
        cut = self.root / "cut-tape"
        m = build(packed, cut)
        self.assertEqual(m["status"], "complete_with_gaps")
        self.assertLess(m["last_seq"], 12)
        self.assertEqual(m["gaps"][-1]["kind"], "decode_failure")

    def web(self):
        from dsh_replay.web import ReplayWeb
        _, root = self.make()
        app = ReplayWeb(root, port=0)
        thread = threading.Thread(target=app.server.serve_forever, kwargs=dict(poll_interval=0.01), daemon=True)
        thread.start()
        def stop():
            app.server.shutdown()
            thread.join(timeout=2)
            app.close()
        self.addCleanup(stop)
        return app

    def request(self, app, route, data=None, headers=None):
        req = Request(app.url + route, data=encode(data).encode() if data else None,
                      headers=headers or {})
        with urlopen(req, timeout=3) as response:
            body = response.read()
            return response.status, body, response.headers

    def test_web_starts_paused_and_has_no_future_payload(self):
        app = self.web()
        _, raw, headers = self.request(app, "status")
        result = json.loads(raw)
        self.assertFalse(result["playing"])
        self.assertEqual(result["cursor"], -1)
        self.assertEqual(result["events"], [])
        self.assertNotIn(b"TAIL_ERROR", raw)
        self.assertEqual(headers["Cache-Control"], "no-store")
        with self.assertRaises(HTTPError) as error:
            self.request(app, "event?seq=11&generation=0")
        self.assertEqual(error.exception.code, 409)

    def test_web_seek_and_generation_guards(self):
        app = self.web()
        _, body, _ = self.request(app, "action", dict(command="seek", seq=6))
        generation = json.loads(body)["generation"]
        _, body, _ = self.request(app, "event?seq=6&generation=%d" % generation)
        self.assertEqual(json.loads(body)["envelope"]["native_seq"], 6)
        self.request(app, "action", dict(command="seek", seq=2))
        with self.assertRaises(HTTPError) as error:
            self.request(app, "event?seq=6&generation=%d" % generation)
        self.assertEqual(error.exception.code, 409)

    def test_web_assets_no_log_interpolation_or_external_resources(self):
        app = self.web()
        for path in ("", "viewer.js", "viewer.css"):
            _, body, headers = self.request(app, path)
            self.assertNotIn(b"TAIL_ERROR", body)
            self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        js = (Path(__file__).parents[1] / "dsh_replay/viewer.js").read_text("utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertIn("textContent", js)

    def test_web_capability_and_cross_origin_rejection(self):
        app = self.web()
        with self.assertRaises(HTTPError) as e:
            urlopen(app.origin + "/status", timeout=3)
        self.assertEqual(e.exception.code, 404)
        with self.assertRaises(HTTPError) as e:
            self.request(app, "action", dict(command="next"), {"Origin":"https://example.com"})
        self.assertEqual(e.exception.code, 403)
        with self.assertRaises(HTTPError) as e:
            self.request(app, "status", headers={"Host":"evil.invalid"})
        self.assertEqual(e.exception.code, 403)

    def test_web_rejects_unrecognized_actions(self):
        app = self.web()
        with self.assertRaises(HTTPError) as e:
            self.request(app, "action", dict(command="execute", command_line="DO_NOT_EXECUTE"))
        self.assertEqual(e.exception.code, 400)
        self.assertEqual(app.driver.cursor, -1)


if __name__ == "__main__":
    unittest.main()
