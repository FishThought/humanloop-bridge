"""Shared record-atomic batching and bounded C/D templates; no translator calls."""
import re
from .dataset import wire, sha
from .replay import clip

COMMON_LIMIT, REASON_LIMIT, SKELETON_LIMIT, INPUT_LIMIT = 6144, 6144, 3072, 16384


def common_rows(events):
    rows = []
    for e in events:
        if e["k"] in ("tool/call", "tool/result", "model_text", "todo/write", "user/message", "compaction/summary"):
            d = dict(id=e["id"], kind=e["k"])
            if e.get("tool"):
                d["tool"] = e["tool"]
            if e.get("cid"):
                d["call_id"] = e["cid"]
            text = e.get("text", e.get("args", e.get("output", "")))
            if text:
                d["excerpt"], n = clip(text, 180)
                d["omitted_chars"] = len(text) - len(d["excerpt"]) + e.get("omitted", {}).get("output", {}).get("chars", 0)
            if "error" in e:
                d.update(is_error=e["error"], exit_code=e.get("code"))
            if e.get("todos") is not None:
                d["todo_count"] = len(e["todos"])
            if e.get("diffs"):
                d["diff_files"] = [d["path"] for d in e["diffs"]][:4]
            rows.append(d)
    return rows


def reason_extract(event, limit):
    text = event.get("reason_full", "")
    if not text.strip() or limit < 300:
        return None
    # Deterministic source spans, not an LLM claim about causal importance.
    choices = [(0, min(len(text), 220))]
    anchors = list(re.finditer(r"但是|因此|不过|改用|问题|怀疑|instead|however|therefore", text, flags=re.I))
    for match in anchors[:3]:
        choices.append((max(0, match.start() - 35), min(len(text), match.end() + 100)))
    choices.append((max(0, len(text) - 220), len(text)))
    chosen, spans = set(), []
    for start, end in choices:
        while start < end and start in chosen:
            start += 1
        if start == end:
            continue
        end = next((i for i in range(start, end) if i in chosen), end)
        candidate = dict(start=start, end=end, text=text[start:end])
        trial = dict(event_id=event["id"], total_chars=len(text), spans=spans + [candidate])
        if len(wire(trial)) > limit:
            continue
        chosen.update(range(start, end))
        spans.append(candidate)
    if not spans:
        head, _ = clip(text, max(40, limit - 300))
        spans = [dict(start=0, end=len(head), text=head)]
    spans.sort(key=lambda p: p["start"])
    while spans:
        cursor, omitted = 0, []
        for span in spans:
            if cursor < span["start"]:
                omitted.append([cursor, span["start"]])
            cursor = span["end"]
        if cursor < len(text):
            omitted.append([cursor, len(text)])
        result = dict(event_id=event["id"], total_chars=len(text), spans=spans, omitted_ranges=omitted)
        if len(wire(result)) <= limit:
            return result
        last = spans[-1]
        if len(last["text"]) > 24:
            last["text"] = last["text"][:len(last["text"]) // 2]
            last["end"] = last["start"] + len(last["text"])
        else:
            spans.pop()
    return None


def templates(scope, batch, delta, task_context=None):
    observations = []
    for e in delta:
        flags = e.get("meta_flags", {})
        if e.get("error") is True:
            observations.append(dict(kind="native_tool_error_flag", evidence_ids=[e["id"]]))
        if flags.get("truncated") is True:
            observations.append(dict(kind="native_metadata_truncated", evidence_ids=[e["id"]]))
        if all(isinstance(flags.get(k), int) for k in ("lines", "totalLines")) and flags["lines"] < flags["totalLines"]:
            observations.append(dict(kind="partial_read_observed", evidence_ids=[e["id"]],
                                     limitation="局部读取不等于存在错误"))
    common = dict(scope=scope, batch_id=batch["id"], cutoff=batch["cutoff"],
                  visible_range=[batch["after"], batch["cutoff"]], delta=common_rows(delta),
                  task_context=task_context or dict(objective="unavailable", approved_boundary="unavailable"),
                  static_observations=observations)
    reasoning = [e for e in delta if e.get("reason_full", "").strip()]
    extracts = []
    remaining = REASON_LIMIT - 128
    for i, e in enumerate(reasoning):
        allowance = remaining // max(1, len(reasoning) - i)
        item = reason_extract(e, allowance)
        if item:
            extracts.append(item)
            remaining -= len(wire(item)) + 1
    envelope = dict(base_version=None, current_tree_skeleton=None,
                    skeleton_binding="unbound_template_not_a_model_request",
                    scope=scope, batch_id=batch["id"], analyzer_version="offline-preflight-v1")
    c = dict(envelope, variant="C", common=common, reasoning=[])
    d = dict(envelope, variant="D", common=common, reasoning=extracts)
    too_large = len(wire(common)) > COMMON_LIMIT or len(wire(extracts)) > REASON_LIMIT or len(wire(d)) + SKELETON_LIMIT > INPUT_LIMIT
    report = dict(status="packet_too_large" if too_large else "ready_template", common_bytes=len(wire(common)),
                  c_bytes=len(wire(c)), d_bytes=len(wire(d)), skeleton_reserved_bytes=SKELETON_LIMIT,
                  common_hash=sha(wire(common)), input_limit=INPUT_LIMIT,
                  reasoning_included=len(extracts), reasoning_available=len(reasoning),
                  reasoning_omitted_ids=[e["id"] for e in reasoning if e["id"] not in {r["event_id"] for r in extracts}],
                  actual_api_calls=0, planned_slots=0 if too_large else 1)
    return c, d, report


def batches_for(sample, step_cap=8):
    records = []
    for event in sample["events"]:
        if not records or records[-1][0]["r"] != event["r"]:
            records.append([])
        records[-1].append(event)
    pending, batches, start_steps = [], [], 0

    def flush(reason):
        nonlocal pending, start_steps
        if not pending:
            return
        after = batches[-1]["cutoff"] if batches else 0
        batch = dict(id=sample["id"] + ":batch%04d" % (len(batches) + 1), after=after,
                     cutoff=pending[-1]["r"], reasons=[reason], event_count=len(pending))
        messages = [e for e in sample["events"] if e["r"] <= batch["cutoff"] and e["k"] == "user/message" and e.get("text")]
        context = dict(objective=clip(messages[0]["text"], 600)[0] if messages else "unavailable",
                       objective_source_id=messages[0]["id"] if messages else None,
                       approved_boundary="unavailable_not_inferred")
        c, d, budget = templates(sample["id"], batch, pending, context)
        batch.update(budget=budget, c=c, d=d)
        batches.append(batch)
        pending, start_steps = [], 0

    for record in records:
        if pending and len(wire(dict(delta=common_rows(pending + record)))) + 1400 > COMMON_LIMIT:
            flush("common_budget")
        if any(e["k"] == "step/start" for e in record) and start_steps >= step_cap:
            flush("step_cap")
        pending.extend(record)
        start_steps += sum(e["k"] == "step/start" for e in record)
        k = record[0]["k"]
        if k in ("todo/write", "compaction/summary", "turn/end"):
            flush(k)
        elif k == "tool/call" and record[0].get("tool") == "todo_write":
            flush("todo_submission")
        elif k == "tool/result" and any(e.get("cid") == record[0].get("cid") and e.get("tool") == "todo_write"
                                          for e in sample["events"] if e["r"] <= record[0]["r"]):
            flush("todo_return")
    flush("end_of_sample")
    return batches
