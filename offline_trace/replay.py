"""Read only frozen, redacted events. No final action index enters prefix replay."""
import json
import re
from pathlib import Path
from .dataset import file_hash


def clip(text, limit=2400):
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text, 0
    prefix = raw[:limit].decode("utf-8", "ignore")
    return prefix, len(text) - len(prefix)


def content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return json.dumps(content, ensure_ascii=False) if content is not None else ""


def compact(event):
    row = dict(id=event["event_id"], r=event["record_index"], k=event["kind"],
               turn=event.get("turn"), step=event.get("step"), cid=event.get("call_id"),
               ts=event.get("timestamp"), omitted={})
    def field(key, value, maximum=2400):
        row[key], omitted = clip(value, maximum)
        if omitted:
            row["omitted"][key] = dict(chars=omitted, retained_range=[0, len(row[key])])
    kind = row["k"]
    if kind == "tool/call":
        args = event.get("arguments")
        row["tool"] = event.get("tool_name") or "unknown"
        field("args", args, 3600)
        if isinstance(args, dict):
            row["target"] = str(args.get("path") or args.get("file_path") or args.get("filePath") or "")[:500]
            row["command"] = str(args.get("command") or args.get("cmd") or "")[:1400]
            if row["tool"] == "todo_write" and isinstance(args.get("todos"), list):
                row["todos"] = [dict(content=str(t.get("content", t.get("text", "")))[:500],
                                      status=str(t.get("status", "unknown"))) for t in args["todos"] if isinstance(t, dict)]
    elif kind == "tool/result":
        field("output", content_text(event.get("content")), 5200)
        row["error"] = event.get("is_error")
        meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
        code = event.get("exit_code")
        if code is None:
            code = meta.get("exitCode", meta.get("exit_code"))
        row["code"] = code if isinstance(code, int) and not isinstance(code, bool) else None
        row["target"] = str(meta.get("path") or "")[:500]
        row["meta_flags"] = {k: meta[k] for k in ("operation", "offset", "lines", "totalLines", "truncated", "status") if k in meta}
        row["diffs"] = []
        diffs = meta.get("diffs", [])
        if isinstance(diffs, list):
            for d in diffs[:8]:
                if not isinstance(d, dict):
                    continue
                old, old_n = clip(d.get("oldText", ""), 1500)
                new, new_n = clip(d.get("newText", ""), 1500)
                row["diffs"].append(dict(path=str(d.get("path", ""))[:500], old=old, new=new,
                                         omitted_chars=old_n + new_n))
            if len(diffs) > 8:
                row["omitted"]["diffs"] = dict(items=len(diffs) - 8)
    elif kind in ("model_text", "model_reasoning", "tool_declaration"):
        block = event.get("block", {})
        if kind == "model_reasoning":
            row["reason_full"] = block.get("text", "")
        elif kind == "model_text":
            field("text", block.get("text", ""), 3600)
        else:
            row["tool"] = block.get("name", "unknown")
    elif kind == "todo/write":
        data = event.get("data", {})
        items = data.get("todos", data.get("items", []))
        row["todos"] = [dict(content=str(t.get("content", t.get("text", "")))[:500], status=str(t.get("status", "unknown")))
                         for t in items if isinstance(t, dict)] if isinstance(items, list) else []
    elif kind == "user/message":
        data = event.get("data", {})
        field("text", content_text(data.get("content", data.get("text"))), 1200)
    elif kind in ("compaction/summary", "turn/end"):
        field("text", event.get("data", {}), 1000)
    return row


def load_samples(dataset):
    root = Path(dataset).resolve()
    manifest = json.loads((root / "dataset_manifest.json").read_text("utf-8"))
    if manifest["status"] not in ("complete", "complete_with_gaps"):
        raise ValueError("dataset is not complete")
    samples = []
    for sample in manifest["samples"]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sample["id"]):
            raise ValueError("unsafe sample ID")
        name = "samples/%s/events.redacted.jsonl" % sample["id"]
        path = root / name
        if not path.is_file() or file_hash(path) != sample["files"].get(str(Path(name))):
            # Step1 used native separators in manifest keys.
            expected = next((v for k, v in sample["files"].items() if k.replace("\\", "/") == name), None)
            if not path.is_file() or file_hash(path) != expected:
                raise ValueError("redacted artifact hash mismatch: " + sample["id"])
        events = [compact(json.loads(line)) for line in path.read_bytes().splitlines()]
        if events != sorted(events, key=lambda e: e["r"]):
            raise ValueError("event stream is not in append order")
        if len({e["id"] for e in events}) != len(events):
            raise ValueError("duplicate event IDs")
        gaps = [dict(kind=g["kind"], record_index=g.get("record_index"),
                     visible_at=g.get("record_index") or max((e["r"] for e in events), default=0),
                     detail="采集存在缺口，原文仅保留在第一步本地私有数据中") for g in sample["capture_gaps"]]
        samples.append(dict(id=sample["id"], split=sample["split"],
                            category="合成边界" if sample["synthetic"] else ("工程" if "engineering" in sample["id"] else "探索/修复"),
                            label={"rain-turn6-dev": "雨课堂 · 探索过程", "engineering-turn170-dev": "工程改造 · 待办扩编",
                                   "repair-turn3-heldout": "脚本修复 · 留出样本"}.get(sample["id"], sample["id"]),
                            events=events, gaps=gaps, expected_steps=sample["model_steps"]))
    return samples
