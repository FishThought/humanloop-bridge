import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch

from offline_trace.dataset import (Redactor, actions_from, build_dataset, file_hash, freeze,
                                   normalize, read_records, sha, verify_dataset, wire)
from offline_trace.fixtures import records, write_fixtures


class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.fixtures = write_fixtures(self.root / "fixtures")

    def tearDown(self):
        self.temp.cleanup()

    def build(self, source=None, turn=1, output="dataset"):
        spec = dict(id="case", source=str(source or self.fixtures["boundary"]), turn=turn, split="synthetic")
        result = build_dataset([spec], self.root / output)
        return result, self.root / output

    def events(self, root):
        return [json.loads(line) for line in (root / "private/samples/case/events.jsonl").read_bytes().splitlines()]

    def test_exact_raw_roundtrip_and_source_unchanged(self):
        before = file_hash(self.fixtures["boundary"])
        result, root = self.build()
        events = self.events(root)
        raw = self.fixtures["boundary"].read_bytes().splitlines(keepends=True)
        for event in events:
            key = event["raw_blob"].split(":")[1]
            self.assertEqual((root / "private/blobs" / key).read_bytes(), raw[event["record_index"] - 1])
        self.assertEqual(before, file_hash(self.fixtures["boundary"]))
        self.assertTrue(verify_dataset(root)["ok"])
        self.assertEqual(result["api_calls"], 0)

    def test_reasoning_missing_blank_and_long_present(self):
        _, root = self.build()
        states = [e["reasoning_availability"] for e in self.events(root) if e["kind"] == "assistant/message"]
        self.assertEqual(states, ["blank", "missing"])
        _, root2 = self.build(turn=2, output="second")
        block = next(e for e in self.events(root2) if e["kind"] == "model_reasoning")
        self.assertEqual(block["block"]["text"], "Long synthetic text " * 2000)

    def test_concurrency_not_joined_by_proximity(self):
        _, root = self.build()
        actions = [json.loads(x) for x in (root / "samples/case/actions.jsonl").read_bytes().splitlines()]
        y = next(a for a in actions if a.get("call_id") == "call-y")
        refs = {e["event_id"]: e for e in self.events(root)}
        result = refs[y["result_event_ids"][0]]
        self.assertEqual(result["meta"]["diffs"][0]["path"], "b.py")
        self.assertEqual(len(y["call_event_ids"]), 1)
        self.assertTrue(any(a["state"] == "unmatched" for a in actions))

    def test_duplicate_id_and_late_result_visible(self):
        _, root = self.build()
        actions = actions_from(self.events(root))
        self.assertTrue(next(a for a in actions if a.get("call_id") == "duplicate")["ambiguous"])
        self.assertTrue(next(a for a in actions if a.get("call_id") == "call-x")["ambiguous"])
        first = next(a for a in actions if a.get("call_id") == "arrived-first")
        self.assertFalse(first["missing_call"])
        self.assertEqual(first["state"], "returned_no_error")

    def test_declaration_not_double_counted(self):
        rows = records()[:9]
        events = []
        for i, r in enumerate(rows):
            events.extend(normalize(r, i + 1, "x", "sha256:" + "a" * 64, 1, 1))
        actions = actions_from(events)
        self.assertEqual(sum(bool(a["counted_tool_call"]) for a in actions), 2)
        x = next(a for a in actions if a.get("call_id") == "call-x")
        self.assertEqual(len(x["declaration_event_ids"]), 1)

    def test_wait_timeout_not_execution_failure(self):
        _, root = self.build()
        a = next(a for a in actions_from(self.events(root)) if a.get("call_id") == "wait")
        self.assertEqual(a["state"], "waiting_timeout")

    def test_unknown_fields_and_event_preserved(self):
        _, root = self.build()
        e = next(e for e in self.events(root) if e["kind"] == "future/unknown")
        raw = json.loads((root / "private/blobs" / e["raw_blob"].split(":")[1]).read_bytes())
        self.assertEqual(raw["data"]["payload"]["unrecognized"], "preserve raw")

    def test_gaps_preserved_not_silent(self):
        m, root = self.build(self.fixtures["malformed"])
        self.assertEqual(m["status"], "complete_with_gaps")
        gap = m["samples"][0]["capture_gaps"][0]
        self.assertEqual(gap["kind"], "invalid_record")
        p = root / "private/blobs" / gap["raw_blob"].split(":")[1]
        self.assertEqual(p.read_bytes(), b"{broken-json\n")

    def test_invalid_utf8_visible(self):
        path = self.root / "utf.jsonl"
        path.write_bytes(wire(dict(type="turn/start", data=dict(turn=1))) + b"\n\xff\n")
        m, _ = self.build(path)
        self.assertEqual(m["status"], "complete_with_gaps")

    def test_stable_keyed_redaction_preserves_change(self):
        redactor = Redactor(b"fixed-experiment-key")
        events = [dict(cookie="fake_cookie_one_123"), dict(cookie="fake_cookie_two_456"), dict(cookie="fake_cookie_one_123")]
        result = redactor.redact_all(events)
        self.assertEqual(result[0], result[2])
        self.assertNotEqual(result[0], result[1])
        self.assertNotIn("fake_cookie", json.dumps(result))
        self.assertNotEqual(result[0], Redactor(b"another-key").redact_all(events)[0])

    def test_labeled_embedded_and_unlabeled_repeat(self):
        events = [dict(text="repeat fake_cookie_one_123 here"),
                  dict(arguments='{"cookie":"fake_cookie_one_123"}'),
                  dict(text='Cookie: "fake_cookie_one_123"'),
                  dict(text="Authorization: Bearer abcdefghijklmnop")]
        result = Redactor(b"key").redact_all(events)
        text = json.dumps(result)
        self.assertNotIn("fake_cookie_one_123", text)
        self.assertNotIn("abcdefghijklmnop", text)

    def test_secret_key_not_in_manifest(self):
        _, root = self.build()
        key = (root / "private/redaction.key").read_bytes()
        self.assertNotIn(key.hex(), (root / "dataset_manifest.json").read_text())

    def test_bearer_identity_across_representations(self):
        r = Redactor(b"key")
        self.assertEqual(r.token("Authorization", "Bearer abcdefghijk"), r.token("authorization", "abcdefghijk"))

    def test_content_pointer_for_string_and_top_level(self):
        event = normalize(dict(type="assistant/message", content="hello"), 1, "a", "sha256:x", 1, 1)[1]
        self.assertEqual(event["json_pointer"], "/content")
        event = normalize(dict(type="assistant/message", data=dict(message=dict(content="hello"))), 1, "a", "sha256:x", 1, 1)[1]
        self.assertEqual(event["json_pointer"], "/data/message/content")

    def test_multiple_reasoning_blocks_any_present(self):
        value = dict(type="assistant/message", data=dict(content=[dict(type="reasoning", text="real"), dict(type="reasoning", text=" ")]))
        self.assertEqual(normalize(value, 1, "a", "sha256:x", 1, 1)[0]["reasoning_availability"], "present")

    def test_no_output_overwrite(self):
        self.build()
        with self.assertRaises(FileExistsError):
            self.build()

    def test_missing_turn_leaves_failed_manifest(self):
        with self.assertRaisesRegex(ValueError, "turn not found"):
            self.build(turn=999)
        m = json.loads((self.root / "dataset/dataset_manifest.json").read_bytes())
        self.assertEqual(m["status"], "failed")

    def test_path_traversal_sample_rejected(self):
        with self.assertRaises(ValueError):
            build_dataset([dict(id="../x", source=str(self.fixtures["boundary"]), turn=1, split="synthetic")], self.root / "bad")

    def test_source_change_rejects_copy(self):
        original = shutil.copyfileobj
        def change(src, dst, length):
            original(src, dst, length)
            self.fixtures["boundary"].write_bytes(b"changed")
        with patch("offline_trace.dataset.shutil.copyfileobj", side_effect=change):
            with self.assertRaisesRegex(ValueError, "source changed"):
                freeze(self.fixtures["boundary"], self.root / "frozen")

    def test_corruption_detected(self):
        _, root = self.build()
        e = self.events(root)[0]
        (root / "private/blobs" / e["raw_blob"].split(":")[1]).write_bytes(b"corrupt")
        self.assertFalse(verify_dataset(root)["ok"])

    def test_one_source_multiple_isolated_samples(self):
        specs = [dict(id="a", source=str(self.fixtures["boundary"]), turn=1, split="development"),
                 dict(id="b", source=str(self.fixtures["boundary"]), turn=2, split="heldout")]
        m = build_dataset(specs, self.root / "multi")
        self.assertEqual(len(m["source_files"]), 1)
        self.assertEqual([s["split"] for s in m["samples"]], ["development", "heldout"])
        self.assertTrue(all(s["task_id"] is None for s in m["samples"]))

    def test_context_does_not_extend_past_turn_end(self):
        source = self.root / "end.jsonl"
        source.write_bytes(b"\n".join(wire(r) for r in [dict(type="turn/start", data=dict(turn=1)),
             dict(type="turn/end", data=dict(turn=1)), dict(type="user/message", data=dict(content="future prompt"))]) + b"\n")
        m, _ = self.build(source)
        self.assertEqual(m["samples"][0]["selected_records"], 2)


@unittest.skipUnless(shutil.which("node"), "Node needed for zstd frame tests")
class FrameTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def frame(self, payload):
        self.assertLess(len(payload), 256)
        return b"\x28\xb5\x2f\xfd\x20" + bytes([len(payload)]) + (len(payload) * 8 + 1).to_bytes(3, "little") + payload

    def decode(self, data):
        p, report = self.root / "session.zstd", self.root / "frames.json"
        p.write_bytes(data)
        result = b"".join(read_records(p, report))
        return result, json.loads(report.read_bytes())

    def test_multiframe_and_embedded_magic(self):
        a, b = b"first\n", b"payload magic \x28\xb5\x2f\xfd\n"
        out, report = self.decode(self.frame(a) + self.frame(b))
        self.assertEqual(out, a + b)
        self.assertEqual(len(report["frames"]), 2)
        self.assertIsNone(report["failure"])

    def test_partial_tail_not_accepted(self):
        first = self.frame(b"complete\n")
        out, report = self.decode(first + self.frame(b"incomplete\n")[:-1])
        self.assertEqual(out, b"complete\n")
        self.assertEqual(report["failure"]["failed_offset"], len(first))

    def test_corrupt_middle_does_not_resync(self):
        out, report = self.decode(self.frame(b"one\n") + b"BAD!" + self.frame(b"three\n"))
        self.assertEqual(out, b"one\n")
        self.assertEqual(report["failure"]["code"], "invalid_frame_magic")

    def test_skippable_frame(self):
        skip = struct.pack("<II", 0x184D2A50, 7) + b"ignored"
        out, report = self.decode(skip + self.frame(b"two\n"))
        self.assertEqual(out, b"two\n")
        self.assertEqual(report["frames"][0]["kind"], "skippable")

    def test_line_spanning_frames(self):
        out, report = self.decode(self.frame(b'{"type":') + self.frame(b'"unknown"}\n'))
        self.assertEqual(out, b'{"type":"unknown"}\n')


if __name__ == "__main__":
    unittest.main()
