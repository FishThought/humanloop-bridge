# -*- coding: utf-8 -*-
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from distiller import Distiller, build_input
from distiller.signals import digest, wire, analyze, result_facts, decision_excerpt, excerpt
from distiller.adapter import ReplayConsumer
from dsh_replay.store import build, Tape
from dsh_replay.driver import Driver


def event(seq, kind, **data):
    return dict(seq=seq, time=1000 + seq * 10, type=kind, data=data)


def envelope(raw, speed=1):
    return dict(schema="humanloop.raw-event/v1", dataset_id="fixture", session_id="s", native_seq=raw["seq"],
                source_ref=dict(sha256="fixture-source", offset=raw["seq"] * 100, length=100), payload=raw,
                replay=dict(speed=speed, generation=0))


def call(seq, cid="a", name="pwsh", args=None):
    return event(seq, "tool/call", callId=cid, name=name, arguments=args or dict(command="python -m pytest tests/test_a.py -q"))


def result(seq, cid="a", text="3 passed\nEXIT=0", error=False, **extra):
    return event(seq, "tool/result", message=dict(toolCallId=cid, isError=error, content=text), **extra)


def run(rows):
    e = Distiller()
    for row in rows:
        e.ingest(envelope(row))
    return e


class ExtractorTests(unittest.TestCase):
    def test_middle_and_tail_error_survive(self):
        text = "noise\n" * 2000 + "AssertionError: middle\n" + "noise\n" * 2000 + "KeyError: final"
        sample = excerpt(text, 200)
        self.assertIn("middle", sample["text"])
        self.assertIn("final", sample["text"])
        self.assertTrue(sample["omissions"])

    def test_long_critical_line_reports_over_budget(self):
        self.assertTrue(excerpt("AssertionError: " + "x" * 5000, 200)["over_budget"])

    def test_reason_spans_are_literal_and_bounded(self):
        text = "a" * 1000 + "但是改用另一个入口" + "b" * 1000
        sample = decision_excerpt(text)
        for span in sample["spans"]:
            self.assertEqual(span["text"], text[span["start"]:span["end"]])
        self.assertLessEqual(sum(len(s["text"]) for s in sample["spans"]), 600)

    def test_powershell_complex_not_an_ast(self):
        self.assertFalse(analyze("pwsh", dict(command="$x=1; python -m pytest"))["parse_complete"])

    def test_probe_identity_includes_path_and_auth(self):
        values = [analyze("pwsh", dict(command=cmd))["merge_key"] for cmd in ("curl https://example.test/a", "curl https://example.test/b", "curl -H auth:changed https://example.test/a")]
        self.assertEqual(len(set(values)), 3)

    def test_read_code_is_not_runtime_failure(self):
        facts = result_facts(dict(message=dict(content="raise AssertionError: example", isError=False)), analyze("read", dict(path="a.py")))
        self.assertFalse(facts["observed_issue"])

    def test_http_is_observation_not_goal_verdict(self):
        facts = result_facts(dict(message=dict(content="HTTP/1.1 403\nHTTP 302", isError=False), exit_code=0), analyze("pwsh", dict(command="curl https://example.test/a")))
        self.assertEqual(facts["observations"][0]["trajectory"], [403, 302])
        self.assertEqual(facts["goal_verification"], "unknown")
        self.assertEqual(facts["execution"]["state"], "returned_no_error")

    def test_diff_is_real_hunk_not_path_only(self):
        facts = result_facts(dict(meta=dict(diffs=[dict(path="x.py", oldText="return 1\n", newText="return 2\n")])), analyze("edit", dict(path="x.py")))
        self.assertIn("+return 2", facts["diffs"][0]["native"]["text"])

    def test_exit_bool_not_int(self):
        facts = result_facts(dict(exit_code=True), analyze("read", {}))
        self.assertEqual(facts["execution"]["exit_codes"], [])

    def test_probe_plain_status_line(self):
        facts = result_facts(dict(content="403 Forbidden"), analyze("pwsh", dict(command="curl https://example.test/a")))
        self.assertEqual(facts["observations"][0]["trajectory"], [403])

    def test_masked_test_failure_not_green(self):
        facts = result_facts(dict(content="1 failed, 3 passed", exit_code=0), analyze("pwsh", dict(command="python -m pytest")))
        self.assertTrue(facts["observed_issue"])
        self.assertEqual(facts["goal_verification"], "unknown")

    def test_separate_stderr_diagnostics_preserved(self):
        facts = result_facts(dict(stdout="routine", stderr="AssertionError: stderr-tail"), analyze("pwsh", dict(command="python -m pytest")))
        self.assertTrue(facts["observed_issue"])
        self.assertIn("stderr-tail", facts["output"]["text"])


class EngineTests(unittest.TestCase):
    def test_coverage_and_no_input_mutation(self):
        rows = [event(0, "turn/start", turn=1), call(1), event(2, "step/end"), result(3), event(4, "future/unknown", extra=7)]
        before = copy.deepcopy(rows)
        s = run(rows).snapshot()
        self.assertEqual(before, rows)
        self.assertEqual(s["statistics"]["raw_events"], 5)
        self.assertTrue(s["statistics"]["coverage_exactly_once"])
        self.assertEqual(s["statistics"]["calls"], 1)

    def test_duplicate_identical_delivery_is_noop(self):
        e = run([call(0)])
        before = e.snapshot()
        self.assertTrue(e.ingest(envelope(call(0), 60))["replayed"])
        self.assertEqual(before, e.snapshot())

    def test_conflicting_delivery_rejected(self):
        e = run([call(0)])
        with self.assertRaisesRegex(ValueError, "conflict"):
            e.ingest(envelope(call(0, "other")))

    def test_gap_rejected(self):
        e = run([call(0)])
        with self.assertRaisesRegex(ValueError, "noncontiguous"):
            e.ingest(envelope(result(2)))

    def test_dataset_scope_rejected(self):
        e = run([call(0)])
        value = envelope(result(1)); value["dataset_id"] = "foreign"
        with self.assertRaisesRegex(ValueError, "dataset"):
            e.ingest(value)

    def test_multiple_pending_and_no_future_return(self):
        e = run([call(0, "a"), call(1, "b"), result(2, "b")])
        self.assertEqual(e.snapshot()["statistics"]["pending_calls"], 1)
        a = next(a for a in e.actions.values() if a["call_id"] == "a")
        self.assertIsNone(a["facts"])

    def test_late_return_does_not_rewrite_sealed_block(self):
        e = run([call(0), event(1, "human/intervention", text="pause")])
        old = copy.deepcopy(e.blocks[0])
        e.ingest(envelope(result(2)))
        self.assertEqual(old, e.blocks[0])
        self.assertEqual(e.blocks[-1]["kind"], "result_observation")

    def test_sealed_hash_valid_and_stable(self):
        e = run([call(0), result(1), event(2, "turn/end")])
        for block in e.blocks:
            self.assertEqual(block["sealed_sha256"], digest({k: v for k, v in block.items() if k != "sealed_sha256"}))

    def test_no_implicit_end_of_file_success(self):
        self.assertEqual(next(iter(run([call(0)]).actions.values()))["state"], "pending")

    def test_result_before_call_stays_ambiguous(self):
        e = run([result(0), call(1)])
        self.assertEqual(next(iter(e.actions.values()))["state"], "ambiguous")

    def test_duplicate_results_stay_ambiguous(self):
        e = run([call(0), result(1), result(2)])
        self.assertEqual(next(iter(e.actions.values()))["state"], "ambiguous")

    def test_unmatched_not_invented_call(self):
        s = run([result(0, None)]).snapshot()
        self.assertEqual(s["statistics"]["calls"], 0)
        self.assertEqual(s["statistics"]["results"], 1)
        self.assertEqual(s["actions"][0]["state"], "unmatched")

    def test_duplicate_call_not_counted_as_one(self):
        e = run([call(0), call(1)])
        self.assertEqual(e.snapshot()["statistics"]["calls"], 2)
        self.assertEqual(next(iter(e.actions.values()))["state"], "ambiguous")

    def test_failure_is_not_resolved_by_ls(self):
        e = run([call(0), result(1, text="AssertionError: quota\nEXIT=1"), call(2, "b", args=dict(command="ls")), result(3, "b", "EXIT=0")])
        self.assertEqual(list(e.issues.values())[0]["state"], "unresolved")

    def test_same_verification_command_can_resolve_observation_only(self):
        e = run([call(0), result(1, text="AssertionError: quota\nEXIT=1"), call(2, "b"), result(3, "b")])
        self.assertEqual(list(e.issues.values())[0]["state"], "resolved_observation")
        self.assertEqual(e.verified_facts[0]["goal_verification"], "unknown")

    def test_new_turn_does_not_resolve_old_turn_error(self):
        e = run([event(0, "turn/start", turn=1), call(1), result(2, text="EXIT=1"), event(3, "turn/start", turn=2), call(4, "b"), result(5, "b")])
        self.assertEqual(list(e.issues.values())[0]["state"], "unresolved")

    def test_environment_change_does_not_resolve_old_error(self):
        e = run([call(0), result(1, text="EXIT=1"), event(2, "environment/changed"), call(3, "b"), result(4, "b")])
        self.assertEqual(list(e.issues.values())[0]["state"], "unresolved")

    def test_http_issue_not_resolved_by_unrelated_200(self):
        e = run([call(0, args=dict(command="curl https://example.test/a")), result(1, text="HTTP 403"), call(2, "b", args=dict(command="curl https://example.test/b")), result(3, "b", "HTTP 200")])
        self.assertEqual(list(e.issues.values())[0]["state"], "unresolved")

    def test_todo_request_not_committed(self):
        e = run([call(0, name="todo_write", args=dict(todos=[dict(id="t1", content="request", status="completed")]))])
        self.assertIsNone(e.todos)

    def test_native_todo_preserves_content_and_delta(self):
        e = run([event(0, "todo/write", todos=[dict(id="t1", content="inspect", status="pending")]), event(1, "todo/write", todos=[dict(id="t1", content="inspect", status="in_progress")])])
        self.assertEqual(e.todo_deltas[1]["before"]["items"][0]["status"], "pending")
        self.assertEqual(e.todos["items"][0]["content"], "inspect")

    def test_user_guidance_not_replacing_original_objective(self):
        e = run([event(0, "user/message", content="original objective"), event(1, "user/message", content="new constraint")])
        p, _ = build_input(e)
        self.assertEqual(p["task"]["objective"]["text"], "original objective")
        self.assertEqual(p["task"]["latest_guidance"]["text"]["text"], "new constraint")

    def test_blank_reasoning_not_invented(self):
        e = run([event(0, "assistant/message", message=dict(content=[dict(type="reasoning", text=" ")]))])
        self.assertEqual(e.blocks[0]["decision_cues"], [])
        self.assertEqual(e.snapshot()["statistics"]["raw_events"], 1)

    def test_protocol_does_not_break_read_folding(self):
        e = run([call(0, name="read", args=dict(path="a.py")), result(1), event(2, "step/end"), event(3, "assistant/message", content="continue reading"), call(4, "b", "read", dict(path="a.py")), result(5, "b")])
        visible = [b for b in e.blocks if not b["hidden"]]
        self.assertEqual(len(visible), 1)
        self.assertEqual(sum(a["record_kind"] == "call" for a in visible[0]["actions"]), 2)

    def test_exact_target_edit_verify_loop(self):
        e = run([call(0, name="edit", args=dict(path="a.js", old_string="x", new_string="y")), result(1), call(2, "b", args=dict(command="node --check a.js")), result(3, "b", "EXIT=0")])
        visible = [b for b in e.blocks if not b["hidden"]]
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0]["kind"], "edit_verify_loop")

    def test_test_filename_similarity_not_coverage(self):
        e = run([call(0, name="edit", args=dict(path="src/a.py")), result(1), call(2, "b", args=dict(command="python -m pytest tests/test_a.py")), result(3, "b")])
        self.assertEqual(len([b for b in e.blocks if not b["hidden"]]), 2)

    def test_playback_metadata_does_not_change_facts(self):
        rows = [call(0), result(1)]
        a, b = Distiller(), Distiller()
        for row in rows:
            a.ingest(envelope(row, 1)); b.ingest(envelope(row, 60))
        self.assertEqual(a.snapshot(), b.snapshot())

    def test_all_previously_sealed_blocks_are_unchanged_at_every_prefix(self):
        rows = [call(0), event(1, "human/intervention"), call(2, "b"), result(3, "a"), result(4, "b"), event(5, "turn/end")]
        e, sealed = Distiller(), {}
        for row in rows:
            e.ingest(envelope(row))
            for block in e.blocks:
                if block["id"] in sealed:
                    self.assertEqual(sealed[block["id"]], block)
                if block["state"] == "sealed":
                    sealed[block["id"]] = copy.deepcopy(block)

    def test_block_limit_not_clock_controls_seal(self):
        e = Distiller(max_actions=1)
        for row in [call(0), result(1), call(2, "b"), result(3, "b")]:e.ingest(envelope(row))
        self.assertEqual(len([b for b in e.blocks if not b["hidden"]]), 2)

    def test_source_gap_is_owned_boundary(self):
        e = run([event(0, "source/gap", reason="missing")])
        self.assertEqual(len(e.gaps), 1)
        self.assertTrue(e.snapshot()["statistics"]["coverage_exactly_once"])


class PacketTests(unittest.TestCase):
    def setUp(self):
        self.e = run([event(0, "user/message", content="goal"), call(1), result(2, text="AssertionError: failed\nEXIT=1"), call(3, "b"), result(4, "b")])

    def test_nine_sections_and_zero_dispatch(self):
        p, b = build_input(self.e, 2)
        self.assertTrue(set(("identity", "task", "scope", "delta_blocks", "carry", "tree", "memory", "controls", "limits")) <= set(p))
        self.assertFalse(b["model_ready"])
        self.assertEqual(b["actual_api_calls"], 0)

    def test_hash_and_exact_bytes(self):
        p, b = build_input(self.e)
        body = copy.deepcopy(p); del body["identity"]["request_hash"]
        self.assertEqual(p["identity"]["request_hash"], digest(body))
        self.assertEqual(b["input_bytes"], len(wire(p).encode("utf-8")))

    def test_old_context_not_new_ownership(self):
        p, _ = build_input(self.e, 2)
        self.assertTrue(p["carry"]["context_only_blocks"])
        for block in p["delta_blocks"]:
            self.assertTrue(all(self.e.evidence[i]["seq"] > 2 for i in block["owned_event_ids"]))
            self.assertTrue(all(a["seq"] > 2 for a in block["actions"]))

    def test_references_resolve_and_are_visible(self):
        from distiller.packet import _refs
        p, _ = build_input(self.e, 2)
        cat = {r["ref"] for r in p["carry"]["evidence_catalog"]}
        self.assertTrue(_refs(p) <= cat)
        self.assertTrue(all(r["observed_seq"] <= 4 for r in p["carry"]["evidence_catalog"]))

    def test_budget_overflow_is_explicit_not_truncation(self):
        p, b = build_input(self.e, max_bytes=1024)
        self.assertEqual(b["status"], "packet_too_large")
        self.assertIn("AssertionError", wire(p))

    def test_future_after_rejected(self):
        with self.assertRaises(ValueError):build_input(self.e, 10)

    def test_unbound_tree_not_fabricated(self):
        p, _ = build_input(self.e)
        self.assertIsNone(p["tree"]["version"])
        self.assertEqual(p["tree"]["nodes"], [])

    def test_foreign_tree_rejected(self):
        with self.assertRaises(ValueError):build_input(self.e, tree=dict(version=0, dataset_id="other", through_seq=-1))

    def test_future_tree_rejected(self):
        with self.assertRaises(ValueError):build_input(self.e, 2, tree=dict(version=0, dataset_id="fixture", through_seq=3))

    def test_valid_empty_bound_tree_and_dangling_refs(self):
        tree = dict(version=0, dataset_id="fixture", through_seq=-1, nodes=[], active_path=[], editable_node_ids=[])
        p, _ = build_input(self.e, -1, tree=tree)
        self.assertEqual(p["identity"]["base_tree_version"], 0)
        tree["nodes"] = [dict(refs=["missing"])]
        with self.assertRaisesRegex(ValueError, "dangling"):build_input(self.e, -1, tree=tree)

    def test_memory_omissions_explicit(self):
        rows = []
        for i in range(5):
            rows += [call(2*i, str(i), args=dict(command="python -m pytest tests/test_%d.py" % i)), result(2*i+1, str(i), "EXIT=1")]
        p, _ = build_input(run(rows), memory_limit=2)
        self.assertTrue(p["memory"]["memory_incomplete"])
        self.assertEqual(p["memory"]["omitted_issue_count"], 3)

    def test_old_issue_keeps_readable_diagnostic_not_only_hash(self):
        e = run([call(0), result(1, text="AssertionError: quota\nEXIT=1"), event(2, "human/intervention"), call(3, "b", args=dict(command="ls")), result(4, "b", "EXIT=0")])
        p, _ = build_input(e, 4)
        self.assertIn("AssertionError: quota", wire(p["memory"]["unresolved_issues"]))


class ReplayIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.rows = [event(0, "user/message", content="test goal"), call(1), event(2, "step/start", step=2), result(3, text="noise\n"*3000 + "AssertionError: tail\nEXIT=1"), event(4, "turn/end")]
        source = self.root / "source.jsonl"
        source.write_text(wire(dict(type="session", id="fixture")) + "\n" + "\n".join(wire(r) for r in self.rows) + "\n", encoding="utf-8")
        self.path = self.root / "tape"; build(source, self.path)

    def driver(self):
        tape = Tape(self.path); self.addCleanup(tape.close)
        d = Driver(tape, "step"); return d, ReplayConsumer(d)

    def test_reset_invalidates_and_explicit_rebuild_restores_prefix(self):
        d, c = self.driver(); d.run(3); expected = c.engine.snapshot()
        d.seek(2)
        self.assertFalse(c.ready)
        with self.assertRaisesRegex(ValueError, "rebuild"):
            d.next_event()
        c.rebuild_to(3)
        self.assertEqual(c.engine.snapshot(), expected)

    def test_attach_mid_tape_rejected(self):
        d, c = self.driver(); c.dispose(); d.next_event()
        with self.assertRaises(ValueError):ReplayConsumer(d)

    def test_prefix_packet_never_sees_tail_early(self):
        d, c = self.driver(); d.run(2)
        p, _ = build_input(c.engine)
        self.assertNotIn("AssertionError: tail", wire(p))
        d.next_event(); p, _ = build_input(c.engine)
        self.assertIn("AssertionError: tail", wire(p))

    def test_cli_writes_new_output_no_overwrite(self):
        target = self.root / "output"
        cmd = [sys.executable, "-m", "distiller", "build", str(self.path), "--output", str(target)]
        a = subprocess.run(cmd, capture_output=True); b = subprocess.run(cmd, capture_output=True)
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(b.returncode, 2)
        facts = json.loads((target / "facts.json").read_text("utf-8"))
        self.assertEqual(facts["statistics"]["raw_events"], 5)

    def test_http_prefix_guard_seek_and_packet(self):
        from distiller.web import ReviewWeb
        app = ReviewWeb(self.path)
        thread = threading.Thread(target=app.server.serve_forever, daemon=True); thread.start()
        try:
            def get(path):
                with urlopen(app.url + path, timeout=10) as r:return json.load(r)
            self.assertEqual(get("status")["cursor"], -1)
            with self.assertRaises(HTTPError) as caught:get("event?seq=0&generation=0")
            self.assertEqual(caught.exception.code, 409)
            req = Request(app.url + "action", data=wire(dict(command="seek", seq=3)).encode(), headers={"Content-Type":"application/json"})
            with urlopen(req) as r:state = json.load(r)
            self.assertEqual(state["cursor"], 3)
            generation = state["generation"]
            self.assertIn("tail", wire(get("packet?generation=%d" % generation)))
            with self.assertRaises(HTTPError):get("event?seq=4&generation=%d" % generation)
            with self.assertRaises(HTTPError):get("packet?generation=0")
        finally:
            app.server.shutdown(); thread.join(timeout=3); app.close()


if __name__ == "__main__":unittest.main()
