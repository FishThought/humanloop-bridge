"""Frozen, provenance-preserving datasets; no network or production dependencies."""
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

from . import VERSION


def wire(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def write_json(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(wire(value) + b"\n")


def json_lines(path, values):
    with Path(path).open("wb") as f:
        for value in values:
            f.write(wire(value) + b"\n")


def blob(root, raw):
    key = sha(raw)
    path = root / "blobs" / key
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(raw)
    elif file_hash(path) != key:
        raise ValueError("content-addressed blob collision/corruption")
    return "sha256:" + key


def freeze(source, destination):
    """Fail closed on changing inputs. Never claim an atomic application snapshot."""
    source, destination = Path(source), Path(destination)
    if source.is_symlink() or not source.is_file():
        raise ValueError("source must be a regular, non-symlink file")
    before = source.stat()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as src, destination.open("xb") as dst:
        opened = os.fstat(src.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
            raise ValueError("source changed before copy")
        shutil.copyfileobj(src, dst, 1024 * 1024)
    after = source.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("source changed during copy; frozen copy not accepted")
    expected = file_hash(destination)
    if expected != file_hash(source) or source.stat().st_mtime_ns != after.st_mtime_ns:
        raise ValueError("source prefix/content changed on verification")
    return dict(path=str(source.resolve()), frozen_path=str(destination.resolve()),
                sha256=expected, bytes=before.st_size, mtime_ns=before.st_mtime_ns,
                consistency="stable_file_copy_verified_not_atomic_runtime_snapshot")


def read_records(path, frame_report):
    """Yield exact JSONL lines, including malformed/blank lines, without whole-log decoding in RAM."""
    if Path(path).suffix.lower() not in (".zstd", ".zst"):
        with Path(path).open("rb") as f:
            yield from f
        write_json(frame_report, dict(format="jsonl", failure=None))
        return
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node >=22.15 required for isolated zstd decoder")
    decoder = Path(__file__).with_name("decode.mjs")
    with subprocess.Popen([node, str(decoder), str(path), str(frame_report)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            yield from proc.stdout
        except BaseException:
            proc.terminate()
            proc.communicate()
            raise
        stderr = proc.stderr.read()
        rc = proc.wait()
    if rc not in (0, 2) or not Path(frame_report).is_file():
        raise RuntimeError("decoder failed rc=%s: %s" % (rc, stderr.decode("utf-8", "replace")[:500]))


def parse_args(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def call_id(data):
    message = data.get("message") if isinstance(data.get("message"), dict) else {}
    source = message.get("source") if isinstance(message.get("source"), dict) else {}
    return data.get("callId") or data.get("call_id") or message.get("toolCallId") or source.get("callId")


def normalize(record, index, scope, raw_ref, turn, step):
    """One envelope per record, plus independently typed assistant content blocks."""
    data = record.get("data") if isinstance(record.get("data"), dict) else record
    message = data.get("message") if isinstance(data.get("message"), dict) else {}
    kind = record.get("type") or "unknown"
    content = message.get("content", data.get("content", data.get("text")))
    base = dict(event_id="%s:R%07d" % (scope, index), replay_scope=scope,
                record_index=index, native_seq=record.get("seq"), native_type=kind,
                timestamp=record.get("time", record.get("ts")), turn=data.get("turn", turn),
                step=data.get("step", step), origin="dsh_native_log", raw_blob=raw_ref,
                json_pointer="", kind=kind, call_id=call_id(data), availability="present")
    event = dict(base)
    if kind == "tool/call":
        event.update(tool_name=data.get("name") or data.get("tool"),
                     arguments=parse_args(data.get("arguments", data.get("input"))))
    if kind == "tool/result":
        event.update(content=content, meta=data.get("meta"),
                     is_error=message.get("isError", data.get("isError", data.get("is_error"))),
                     exit_code=data.get("exit_code"))
    if kind == "assistant/message":
        event["usage"] = data.get("usage")
        event["reasoning_availability"] = "missing"
    if kind in ("todo/write", "compaction/summary", "model/selection", "request/context",
                "job/registered", "job/settled", "workspace/changes", "user/message", "turn/end"):
        event["data"] = data
    result = [event]
    if kind == "assistant/message":
        blocks = content if isinstance(content, list) else ([dict(type="text", text=content)] if isinstance(content, str) else [])
        for i, block in enumerate(blocks):
            if not isinstance(block, dict):
                block = dict(type="unknown", value=block)
            bkind = block.get("type", "unknown")
            prefix = "/data" if isinstance(record.get("data"), dict) else ""
            content_pointer = prefix + ("/message/content" if message else ("/content" if "content" in data else "/text"))
            item = dict(base, event_id=base["event_id"] + ":B%d" % i,
                        kind={"reasoning": "model_reasoning", "text": "model_text",
                              "tool-call": "tool_declaration"}.get(bkind, "model_content"),
                        json_pointer=content_pointer + ("/" + str(i) if isinstance(content, list) else ""),
                        block=block, call_id=block.get("callId") or block.get("id"))
            if bkind in ("text", "reasoning"):
                value = block.get("text")
                item["availability"] = "present" if isinstance(value, str) and value.strip() else "blank"
                if bkind == "reasoning":
                    if event["reasoning_availability"] != "present":
                        event["reasoning_availability"] = item["availability"]
            result.append(item)
    return result


class Redactor:
    """Keyed, experiment-scoped pseudonyms, NOT an assertion of complete secret detection."""
    sensitive = re.compile(r"(?i)^(cookie|set-cookie|authorization|password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|token)$")
    labeled = re.compile(r'''(?ix)(\b(?:cookie|set-cookie|authorization|password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|token)\b["']?\s*[:=]\s*)(?:"([^"\r\n]+)"|'([^'\r\n]+)'|([^\s,;}\r\n]+))''')
    bearer = re.compile(r"(?i)\bBearer\s+([a-z0-9._~+/=-]{4,})")
    pem = re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z ]+ )?PRIVATE KEY-----")

    def __init__(self, key):
        self.key, self.known, self.counts, self.fingerprints = key, {}, Counter(), {}

    def token(self, kind, value):
        label = kind.upper().replace("-", "_")
        canonical_value = re.sub(r"(?i)^Bearer\s+", "", value) if label == "AUTHORIZATION" else value
        identity = label + "\0" + canonical_value
        digest = hmac.new(self.key, identity.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
        marker = "[%s#%s]" % (label, digest)
        if marker in self.fingerprints and self.fingerprints[marker] != identity:
            raise ValueError("redaction fingerprint collision")
        self.fingerprints[marker] = identity
        if len(value) >= 8:
            self.known[value] = marker
        self.counts[label] += 1
        return marker

    def redact(self, value):
        if isinstance(value, dict):
            return {k: self.token(k, v) if self.sensitive.fullmatch(k) and isinstance(v, str)
                    else self.redact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        if not isinstance(value, str):
            return value
        # Parse JSON embedded in tool arguments/text when possible, retaining its contents semantically.
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, (dict, list)):
            return json.dumps(self.redact(parsed), ensure_ascii=False)
        text = self.pem.sub(lambda m: self.token("private_key", m.group()), value)
        text = self.bearer.sub(lambda m: "Bearer " + self.token("authorization", m.group(1)), text)

        def replace(match):
            label = re.match(r"[\w-]+", match.group(1)).group()
            secret = next(v for v in match.groups()[1:] if v is not None)
            if secret.startswith("[") and "#" in secret:
                return match.group()
            return match.group(1) + '"' + self.token(label, secret) + '"'
        return self.labeled.sub(replace, text)

    def redact_all(self, events):
        # Discover values before replacing unlabeled repeats in earlier reasoning/diffs.
        for event in events:
            self.redact(event)
        def replace_known(value):
            if isinstance(value, dict):
                return {k: replace_known(v) for k, v in value.items()}
            if isinstance(value, list):
                return [replace_known(v) for v in value]
            if isinstance(value, str):
                for original in sorted(self.known, key=len, reverse=True):
                    value = value.replace(original, self.known[original])
            return value
        # Copy registry first: redact() can add sightings but never changes already assigned identities.
        return [replace_known(self.redact(event)) for event in events]


def result_state(event, tool):
    meta = event.get("meta") or {}
    code = event.get("exit_code")
    if code is None and isinstance(meta, dict):
        code = meta.get("exitCode", meta.get("exit_code"))
    if not isinstance(code, int) or isinstance(code, bool):
        code = None
    text = json.dumps(event.get("content"), ensure_ascii=False)
    if tool and "hl_wait_decision" in tool and re.search(r"(?i)timed?\s*out|timeout", text):
        return "waiting_timeout", code
    if isinstance(meta, dict) and meta.get("status") in ("cancelled", "canceled", "denied", "rejected"):
        return meta["status"], code
    if code is not None and not isinstance(code, bool) and code != 0:
        return "execution_error", code
    if event.get("is_error"):
        return "tool_error", code
    return "returned_no_error" if event.get("is_error") is False or code == 0 else "returned_unknown", code


def actions_from(events):
    """Final-cutoff action index; prefix consumers must filter refs by their cutoff."""
    grouped, anonymous = {}, []
    for event in events:
        if event["kind"] not in ("tool/call", "tool/result", "tool_declaration"):
            continue
        cid = event.get("call_id")
        if not cid:
            if event["kind"] == "tool_declaration":
                continue
            anonymous.append(event)
            continue
        key = (event.get("turn"), cid)
        grouped.setdefault(key, []).append(event)
    rows = []
    for key, group in sorted(grouped.items(), key=lambda item: min(e["record_index"] for e in item[1])):
        calls = [e for e in group if e["kind"] == "tool/call"]
        results = [e for e in group if e["kind"] == "tool/result"]
        declarations = [e for e in group if e["kind"] == "tool_declaration"]
        tool = calls[0].get("tool_name") if calls else (declarations[0]["block"].get("name") if declarations else None)
        ambiguous = len(calls) > 1 or len(results) > 1
        state, code = result_state(results[0], tool) if len(results) == 1 and not ambiguous else ("ambiguous" if ambiguous else "pending_result", None)
        rows.append(dict(action_id=group[0]["event_id"] + ":action", turn=key[0], call_id=key[1],
                         tool_name=tool, call_event_ids=[e["event_id"] for e in calls],
                         result_event_ids=[e["event_id"] for e in results],
                         declaration_event_ids=[e["event_id"] for e in declarations],
                         state=state, exit_code=code, ambiguous=ambiguous,
                         counted_tool_call=len(calls) == 1,
                         observed_call_records=len(calls),
                         association="native_id_within_source_turn", missing_call=not bool(calls),
                         projection="final_cutoff_not_prefix_safe_without_ref_filter"))
    for event in anonymous:
        rows.append(dict(action_id=event["event_id"] + ":unmatched", turn=event.get("turn"), call_id=None,
                         tool_name=event.get("tool_name"), state="unmatched", counted_tool_call=event["kind"] == "tool/call",
                         observed_call_records=int(event["kind"] == "tool/call"),
                         source_event_ids=[event["event_id"]], association="none"))
    return rows


def process_source(source, specs, root):
    source_id = "source-" + sha(str(Path(source).resolve()).encode("utf-8"))[:16]
    target = root / "private" / "sources" / source_id / Path(source).name
    frozen = freeze(source, target)
    report_path = target.with_name("frames.json")
    groups = {s["id"]: [] for s in specs}
    stats = {s["id"]: dict(record_count=0, gaps=[], turns=set(), steps=set(), indices=[]) for s in specs}
    current_turn, current_step, records, malformed = None, None, 0, 0
    for line_no, raw in enumerate(read_records(target, report_path), 1):
        if not raw.strip():
            continue
        records += 1
        try:
            obj = json.loads(raw.decode("utf-8", "strict"))
            if not isinstance(obj, dict):
                raise ValueError("non-object record")
        except (ValueError, UnicodeError):
            malformed += 1
            for spec in specs:
                if spec["turn"] == current_turn:
                    ref = blob(root / "private", raw)
                    stats[spec["id"]]["gaps"].append(dict(kind="invalid_record", record_index=records,
                                                           physical_line=line_no, raw_blob=ref))
            continue
        data = obj.get("data") if isinstance(obj.get("data"), dict) else obj
        if obj.get("type") == "turn/start":
            current_turn, current_step = data.get("turn"), None
        if obj.get("type") == "step/start":
            current_step = data.get("step")
        effective_turn = data.get("turn", current_turn)
        for spec in specs:
            if effective_turn != spec["turn"]:
                continue
            raw_ref = blob(root / "private", raw)
            normalized = normalize(obj, records, spec["id"], raw_ref, effective_turn,
                                   current_step if effective_turn == current_turn else None)
            for item in normalized:
                item["turn_origin"] = "native" if "turn" in data else "stream_context"
            groups[spec["id"]].extend(normalized)
            s = stats[spec["id"]]
            s["record_count"] += 1
            s["indices"].append(records)
            s["turns"].add(effective_turn)
            if obj.get("type") == "step/start":
                s["steps"].add(data.get("step"))
        if obj.get("type") == "turn/end" and data.get("turn", current_turn) == current_turn:
            current_turn, current_step = None, None
    frame_data = json.loads(report_path.read_text("utf-8"))
    frozen.update(id=source_id, total_records=records, malformed_records=malformed,
                  frame_report=str(report_path.relative_to(root)), decoder_failure=frame_data.get("failure"),
                  frame_count=len(frame_data.get("frames", [])))
    return frozen, groups, stats


def build_dataset(specs, output):
    output = Path(output).resolve()
    if not specs:
        raise ValueError("at least one sample required")
    ids = [s["id"] for s in specs]
    if len(ids) != len(set(ids)) or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", s) for s in ids):
        raise ValueError("sample IDs must be unique portable names")
    for s in specs:
        if s.get("split") not in ("development", "heldout", "synthetic") or not isinstance(s.get("turn"), int):
            raise ValueError("split and integer turn required")
    output.mkdir(parents=True, exist_ok=False)
    (output / ".gitignore").write_text("*\n!.gitignore\n", encoding="utf-8")
    (output / "private").mkdir()
    key = os.urandom(32)
    key_path = output / "private" / "redaction.key"
    key_path.write_bytes(key)
    os.chmod(str(key_path), 0o600)
    manifest = dict(version=VERSION, status="building", api_calls=0, source_files=[], samples=[],
                    redaction=dict(method="HMAC-SHA256, 64-bit display fingerprint, experiment-scoped",
                                   completeness="best_effort_not_certified_for_external_sharing",
                                   raw_location="private/", key_location="private/redaction.key"),
                    production_mutated=False, semantic_translation_executed=False,
                    next_stage_contract=dict(shared_cd_batch_plan=True, historical_attempts_collapsed=True,
                                             local_blind_evaluation=True))
    write_json(output / "dataset_manifest.json", manifest)
    try:
        by_source = {}
        for s in specs:
            by_source.setdefault(str(Path(s["source"]).resolve()), []).append(s)
        for source, source_specs in by_source.items():
            frozen, groups, stats = process_source(source, source_specs, output)
            manifest["source_files"].append(frozen)
            for spec in source_specs:
                events, stat = groups[spec["id"]], stats[spec["id"]]
                if not events:
                    raise ValueError("selected turn not found for sample " + spec["id"])
                sample_dir = output / "samples" / spec["id"]
                sample_dir.mkdir(parents=True)
                raw_dir = output / "private" / "samples" / spec["id"]
                raw_dir.mkdir(parents=True)
                json_lines(raw_dir / "events.jsonl", events)
                # Derived export does not include source paths or raw contents. Raw blob refs remain local-only.
                redactor = Redactor(key)
                sanitized = redactor.redact_all(events)
                json_lines(sample_dir / "events.redacted.jsonl", sanitized)
                actions = actions_from(events)
                json_lines(sample_dir / "actions.jsonl", actions)
                raw_indices = set(stat["indices"])
                start_seen = any(e["kind"] == "turn/start" for e in events)
                end_seen = any(e["kind"] == "turn/end" for e in events)
                reasoning = Counter(e.get("reasoning_availability") for e in events if e["kind"] == "assistant/message")
                gaps = list(stat["gaps"])
                if frozen["decoder_failure"]:
                    gaps.append(dict(kind="source_decode_failure", detail=frozen["decoder_failure"]))
                if not start_seen or not end_seen:
                    gaps.append(dict(kind="incomplete_turn", start_seen=start_seen, end_seen=end_seen))
                entry = dict(id=spec["id"], label=spec.get("label", spec["id"]), split=spec["split"],
                             synthetic=spec["split"] == "synthetic", source_id=frozen["id"],
                             replay_scope=spec["id"], task_id=None, run_id=None, epoch=None,
                             historical_ownership="unavailable_not_inferred_from_active_task",
                             turn=spec["turn"], selection="native_turn_with_stream_context_fallback",
                             record_index_range=[min(raw_indices), max(raw_indices)],
                             native_seq_range=[events[0].get("native_seq"), events[-1].get("native_seq")],
                             selected_records=stat["record_count"], normalized_events=len(events),
                             model_steps=len(stat["steps"]), unique_actions=len(actions),
                             counted_calls=sum(a["observed_call_records"] for a in actions),
                             unambiguous_counted_calls=sum(bool(a["counted_tool_call"]) for a in actions),
                             reasoning_availability=dict(reasoning), capture_gaps=gaps,
                             field_coverage=dict(meta=sum(e.get("meta") is not None for e in events),
                                                 todo=sum(e["kind"] == "todo/write" for e in events),
                                                 model_text=sum(e["kind"] == "model_text" for e in events)),
                             privacy="local_only_review_before_any_external_export",
                             redaction_sightings=dict(redactor.counts),
                             files={str(p.relative_to(output)): file_hash(p) for p in
                                    [raw_dir / "events.jsonl", sample_dir / "events.redacted.jsonl", sample_dir / "actions.jsonl"]})
                manifest["samples"].append(entry)
                write_json(output / "dataset_manifest.json", manifest)
        manifest["status"] = "complete_with_gaps" if any(s["capture_gaps"] for s in manifest["samples"]) else "complete"
        write_json(output / "dataset_manifest.json", manifest)
        return manifest
    except BaseException as exc:
        manifest["status"] = "failed"
        # Do not include arbitrary exception text which could contain source secrets.
        manifest["failure_class"] = type(exc).__name__
        write_json(output / "dataset_manifest.json", manifest)
        raise


def verify_dataset(root):
    root = Path(root).resolve()
    manifest = json.loads((root / "dataset_manifest.json").read_text("utf-8"))
    errors, checked_blobs = [], set()
    for source in manifest["source_files"]:
        frozen = Path(source["frozen_path"])
        if frozen.resolve().parent.parent.parent != (root / "private").resolve():
            errors.append("frozen_path_outside_dataset")
        elif not frozen.is_file() or file_hash(frozen) != source["sha256"]:
            errors.append("frozen_source_hash_mismatch")
    for sample in manifest["samples"]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sample["id"]):
            errors.append("unsafe_sample_id")
            continue
        ids = set()
        for name, expected in sample["files"].items():
            path = (root / name).resolve()
            if root not in path.parents:
                errors.append("unsafe_manifest_path")
            elif not path.is_file() or file_hash(path) != expected:
                errors.append("artifact_hash_mismatch:" + name)
        path = root / "private" / "samples" / sample["id"] / "events.jsonl"
        if not path.is_file():
            errors.append("missing_events")
            continue
        for line in path.read_bytes().splitlines():
            event = json.loads(line)
            if event["event_id"] in ids or event["replay_scope"] != sample["id"]:
                errors.append("duplicate_or_cross_scope_event")
            ids.add(event["event_id"])
            key = event["raw_blob"].split(":", 1)[1]
            if not re.fullmatch(r"[0-9a-f]{64}", key):
                errors.append("invalid_blob_reference")
                continue
            p = root / "private" / "blobs" / key
            if key not in checked_blobs:
                if not p.is_file() or file_hash(p) != key:
                    errors.append("raw_blob_mismatch")
                checked_blobs.add(key)
        actions = root / "samples" / sample["id"] / "actions.jsonl"
        if not actions.is_file():
            errors.append("missing_actions")
            continue
        for line in actions.read_bytes().splitlines():
            a = json.loads(line)
            refs = a.get("call_event_ids", []) + a.get("result_event_ids", []) + a.get("declaration_event_ids", []) + a.get("source_event_ids", [])
            if any(r not in ids for r in refs):
                errors.append("action_reference_missing")
        for gap in sample["capture_gaps"]:
            if gap.get("raw_blob"):
                key = gap["raw_blob"].split(":", 1)[1]
                if not re.fullmatch(r"[0-9a-f]{64}", key):
                    errors.append("invalid_gap_blob_reference")
                    continue
                p = root / "private" / "blobs" / key
                if not p.is_file() or file_hash(p) != key:
                    errors.append("gap_blob_mismatch")
    if manifest["status"] not in ("complete", "complete_with_gaps"):
        errors.append("dataset_not_complete")
    return dict(ok=not errors, samples=len(manifest["samples"]), errors=errors, status=manifest["status"])
