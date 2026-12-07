# -*- coding: utf-8 -*-
"""Frozen original JSONL + read-only SQLite replay index. No production imports."""
import hashlib
import json
import math
import sqlite3
from pathlib import Path

from offline_trace.dataset import freeze, read_records, file_hash, write_json
from . import VERSION, REDUCER_VERSION
from .state import initial, apply, data_of, call_id


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


def valid_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def strict_json(raw):
    def reject(value):
        raise ValueError("non-finite JSON number: " + value)
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key: " + key)
            result[key] = value
        return result
    value = json.loads(raw.decode("utf-8"), parse_constant=reject, object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError("record must be a JSON object")
    return value


def build(source, output, checkpoint_every=200, max_source_bytes=256 * 1024 * 1024,
          max_decoded_bytes=1024 * 1024 * 1024):
    if not isinstance(checkpoint_every, int) or checkpoint_every < 1:
        raise ValueError("checkpoint interval must be positive")
    source, output = Path(source).resolve(), Path(output).resolve()
    if source.stat().st_size > max_source_bytes:
        raise ValueError("source exceeds import limit; current zstd decoder buffers compressed input")
    output.mkdir(parents=True, exist_ok=False)
    (output / ".gitignore").write_text("*\n!.gitignore\n", encoding="utf-8")
    manifest = dict(version=VERSION, status="building", privacy="local_raw_not_redacted",
                    api_calls=0, tools_executed=0, reducer_version=REDUCER_VERSION)
    write_json(output / "manifest.json", manifest)
    db = None
    try:
        frozen = freeze(source, output / ("source" + (".zstd" if source.suffix.lower() in (".zst", ".zstd") else ".jsonl")))
        manifest["source"] = frozen
        decoded = output / "events.jsonl"
        total = 0
        with decoded.open("xb") as dst:
            for raw in read_records(frozen["frozen_path"], output / "frames.json"):
                total += len(raw)
                if total > max_decoded_bytes:
                    raise ValueError("decoded size exceeds import limit")
                dst.write(raw)
        decoded_hash = file_hash(decoded)
        dataset_id = "dsh-replay:" + frozen["sha256"]
        db = sqlite3.connect(str(output / "replay.sqlite"))
        db.executescript("""
          CREATE TABLE events(seq INTEGER PRIMARY KEY, ordinal INTEGER UNIQUE, line INTEGER,
            offset INTEGER, length INTEGER, time_ms REAL, kind TEXT, turn_key TEXT, step_key TEXT,
            call_id TEXT, job_id TEXT);
          CREATE TABLE checkpoints(seq INTEGER PRIMARY KEY, version TEXT, source_hash TEXT,
            state_json TEXT, state_hash TEXT);
          CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
          CREATE INDEX times ON events(time_ms);
          CREATE INDEX kinds ON events(kind);
        """)
        gaps, warnings, header = [], [], None
        first, last, last_time, decreasing, same_time, missing_time = None, None, None, 0, 0, 0
        state, turn, step, offset, count = None, None, None, 0, 0
        with decoded.open("rb") as f:
            for line, raw in enumerate(f, 1):
                here, offset = offset, offset + len(raw)
                try:
                    event = strict_json(raw)
                    seq = event.get("seq")
                    if seq is None and line == 1:
                        if event.get("type") != "session":
                            raise ValueError("unsequenced first record is not a session header")
                        header = event
                        continue
                    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0 or seq > 2**63 - 1:
                        raise ValueError("missing or invalid native seq")
                    if last is not None and seq != last + 1:
                        raise ValueError("nonconsecutive seq: expected %s, got %s" % (last + 1, seq))
                    if first is None:
                        first, state = seq, initial(partial=(seq != 0 or header is None))
                    kind, data = event.get("type", "unknown"), data_of(event)
                    if not isinstance(kind, str):
                        raise ValueError("event type must be a string when supplied")
                    if kind == "turn/start":
                        turn, step = data.get("turn"), None
                    if "turn" in data:
                        event_turn = data["turn"]
                    else:
                        event_turn = turn
                    if kind == "step/start":
                        step = data.get("step")
                    t = event.get("time")
                    if not valid_number(t):
                        t, missing_time = None, missing_time + 1
                    elif last_time is not None:
                        decreasing += int(t < last_time)
                        same_time += int(t == last_time)
                    if t is not None:
                        last_time = t
                    job = data.get("jobId")
                    db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                        seq, count, line, here, len(raw), t, kind, encode(event_turn),
                        encode(data.get("step", step)), call_id(data), job if isinstance(job, str) else None))
                    apply(state, event)
                    count, last = count + 1, seq
                    if count % checkpoint_every == 0 or kind == "turn/end":
                        db.execute("INSERT OR REPLACE INTO checkpoints VALUES (?,?,?,?,?)", (
                            seq, REDUCER_VERSION, decoded_hash, encode(state), digest(state)))
                except (ValueError, UnicodeError, OverflowError) as exc:
                    gaps.append(dict(kind="invalid_record", physical_line=line, offset=here, detail=str(exc)))
                    break  # Preserve every decoded byte, but never replay across a hole.
        frames = json.loads((output / "frames.json").read_text("utf-8"))
        if frames.get("failure"):
            gaps.append(dict(kind="decode_failure", detail=frames["failure"]))
        if missing_time:
            warnings.append(dict(kind="missing_or_invalid_time", count=missing_time))
        if decreasing:
            warnings.append(dict(kind="nonmonotonic_time", count=decreasing))
        if count == 0:
            raise ValueError("no replayable sequenced records")
        session_id = None
        if header:
            session = header.get("session", header)
            if isinstance(session, dict):
                session_id = session.get("id", session.get("sessionId"))
        manifest.update(status="complete_with_gaps" if gaps else "complete", dataset_id=dataset_id,
                        session_id=session_id, records=count, first_seq=first, last_seq=last,
                        header=header, prior_state_unknown=state["prior_state_unknown"],
                        gaps=gaps, warnings=warnings, equal_time_pairs=same_time,
                        time_monotonic=not bool(decreasing), missing_times=missing_time,
                        decoded_bytes=total, decoded_sha256=decoded_hash,
                        limits=dict(source_bytes=max_source_bytes, decoded_bytes=max_decoded_bytes))
        db.execute("INSERT INTO metadata VALUES (?,?)", ("manifest", encode(manifest)))
        db.commit()
        db.close()
        db = None
        manifest["index_sha256"] = file_hash(output / "replay.sqlite")
        write_json(output / "manifest.json", manifest)
        return manifest
    except BaseException as exc:
        if db:
            db.close()
        manifest.update(status="failed", error=str(exc))
        write_json(output / "manifest.json", manifest)
        raise


class Tape:
    """Trusted replay source. Consumers receive envelopes, never a Tape reference."""
    def __init__(self, root, threaded=False):
        self.root = Path(root).resolve()
        self.manifest = json.loads((self.root / "manifest.json").read_text("utf-8"))
        m = self.manifest
        if m.get("status") not in ("complete", "complete_with_gaps"):
            raise ValueError("tape is not replayable")
        for name, expected in (("events.jsonl", m["decoded_sha256"]), ("replay.sqlite", m["index_sha256"])):
            if file_hash(self.root / name) != expected:
                raise ValueError("tape hash mismatch: " + name)
        self.db = sqlite3.connect((self.root / "replay.sqlite").as_uri() + "?mode=ro", uri=True,
                                  check_same_thread=not threaded)
        self.db.row_factory = sqlite3.Row
        self.raw = (self.root / "events.jsonl").open("rb")
        self.first, self.last = m["first_seq"], m["last_seq"]

    def close(self):
        self.raw.close()
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def event(self, seq):
        row = self.db.execute("SELECT * FROM events WHERE seq=?", (seq,)).fetchone()
        if row is None:
            raise ValueError("seq not in accepted prefix")
        self.raw.seek(row["offset"])
        return strict_json(self.raw.read(row["length"]))

    def envelope(self, seq):
        row = self.db.execute("SELECT * FROM events WHERE seq=?", (seq,)).fetchone()
        if row is None:
            raise ValueError("seq not in accepted prefix")
        return dict(schema="humanloop.raw-event/v1", dataset_id=self.manifest["dataset_id"],
                    session_id=self.manifest.get("session_id"), native_seq=seq,
                    source_time_ms=row["time_ms"], record_index=row["line"],
                    source_ref=dict(sha256=self.manifest["decoded_sha256"], offset=row["offset"],
                                    length=row["length"]), payload=self.event(seq))

    def state_at(self, seq, checkpoints=True):
        if not isinstance(seq, int) or isinstance(seq, bool) or not self.first - 1 <= seq <= self.last:
            raise ValueError("seq outside tape")
        start, state = self.first, initial(self.manifest["prior_state_unknown"])
        if checkpoints:
            row = self.db.execute("SELECT * FROM checkpoints WHERE seq<=? ORDER BY seq DESC LIMIT 1", (seq,)).fetchone()
            if row and row["version"] == REDUCER_VERSION and row["source_hash"] == self.manifest["decoded_sha256"]:
                candidate = json.loads(row["state_json"])
                if digest(candidate) == row["state_hash"] and candidate.get("as_of_seq") == row["seq"]:
                    start, state = row["seq"] + 1, candidate
        for number in range(start, seq + 1):
            apply(state, self.event(number))
        return state

    def seq_at_time(self, time_ms):
        if not valid_number(time_ms):
            raise ValueError("time must be finite")
        if not self.manifest["time_monotonic"] or self.manifest["missing_times"]:
            raise ValueError("time seek ambiguous: use seq; timestamps missing or decreasing")
        row = self.db.execute("SELECT MAX(seq) FROM events WHERE time_ms<=?", (time_ms,)).fetchone()
        return self.first - 1 if row[0] is None else row[0]

    def step_end_after(self, seq):
        row = self.db.execute("SELECT seq FROM events WHERE seq>? AND kind='step/end' ORDER BY seq LIMIT 1", (seq,)).fetchone()
        return row[0] if row else self.last

    def prefix(self, through_seq):
        if not self.first - 1 <= through_seq <= self.last:
            raise ValueError("seq outside tape")
        for seq in range(self.first, through_seq + 1):
            yield self.envelope(seq)
