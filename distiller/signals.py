# -*- coding: utf-8 -*-
"""Conservative extractors. Text is inspected, never evaluated or executed."""
import hashlib
import json
import re
import difflib
from urllib.parse import urlsplit


def wire(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(wire(value).encode("utf-8")).hexdigest()


def text_of(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(v.get("text", "") for v in value if isinstance(v, dict) and isinstance(v.get("text"), str))
    return wire(value) if value is not None else ""


DIAGNOSTIC = re.compile(r"(?i)(Traceback \(most recent|\b(?:AssertionError|\w+Error|\w+Exception):|^\s*(?:FAILED |ERROR |fatal error:|panic:)|FullyQualifiedErrorId|ParserError|Permission denied|No such file|command not found|segmentation fault)")
HTTP = re.compile(r"(?i)(?:HTTP(?:/\d(?:\.\d)?)?\s*(?:Error\s*)?[:=]?\s*|(?:status_code|statuscode|http_status)\s*[:=]\s*|[\"']status[\"']\s*:\s*)([1-5]\d{2})\b")
EXIT = re.compile(r"(?im)^\s*(?:EXIT\s*=|rc\s*=|exit_code\s*[:=]|Exit code:|Process exited with code)\s*(-?\d+)\s*$")
PASSED = re.compile(r"\b(\d+)\s+passed\b", re.I)
FAILED = re.compile(r"\b(\d+)\s+failed\b", re.I)
PIVOT = re.compile(r"改用|换用|放弃|换个(?:方法|方向)|instead of|switch(?:ing)? to|abandon", re.I)
NEVER = re.compile(r"(?!)")


def excerpt(text, limit=1400, salient=None):
    """Preserve diagnostic context before sampling routine head/tail lines."""
    lines = text.splitlines()
    if len(text) <= limit:
        return dict(text=text, source_characters=len(text), source_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    kept_line_ranges=[[1, len(lines)]] if lines else [], omissions=[], over_budget=False)
    keep = set()
    matcher = salient or DIAGNOSTIC
    for i, line in enumerate(lines):
        if matcher.search(line):
            keep.update(range(max(0, i - 1), min(len(lines), i + 2)))
    for i in list(range(min(2, len(lines)))) + list(range(max(0, len(lines) - 2), len(lines))):
        if sum(len(lines[j]) for j in keep | {i}) <= limit:
            keep.add(i)
    ranges, omitted, parts = [], [], []
    i = 0
    while i < len(lines):
        start, selected = i, i in keep
        while i < len(lines) and (i in keep) == selected:
            i += 1
        if selected:
            ranges.append([start + 1, i])
            parts.extend("%d: %s" % (j + 1, lines[j]) for j in range(start, i))
        else:
            omitted.append(dict(lines=[start + 1, i], characters=sum(len(s) for s in lines[start:i])))
            parts.append("[省略原文行 %d–%d；完整证据保留]" % (start + 1, i))
    selected_text = "\n".join(parts)
    # A single minified line may be enormous. Its source span remains addressable.
    spans = None
    if not keep:
        selected_text = text[:limit // 2] + "\n[省略中间正文]\n" + text[-limit // 2:]
        spans = [[0, limit // 2], [len(text) - limit // 2, len(text)]]
    return dict(text=selected_text, source_characters=len(text), source_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                kept_line_ranges=ranges, kept_character_ranges=spans, omissions=omitted, over_budget=len(selected_text) > limit)


def decision_excerpt(text, limit=600):
    choices = [(0, min(160, len(text))), (max(0, len(text) - 160), len(text))]
    for m in re.finditer(r"但是|因此|不过|改用|换用|放弃|怀疑|instead|however|therefore", text, re.I):
        choices.append((max(0, m.start() - 35), min(len(text), m.end() + 100)))
    chosen = set()
    for a, b in choices:
        for i in range(a, b):
            if len(chosen) < limit:
                chosen.add(i)
    spans = []
    for i in sorted(chosen):
        if spans and i == spans[-1][1]:
            spans[-1][1] += 1
        else:
            spans.append([i, i + 1])
    return dict(spans=[dict(start=a, end=b, text=text[a:b]) for a, b in spans],
                source_characters=len(text), omitted_characters=len(text) - len(chosen))


def parse_arguments(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return dict(unparsed=value)
    return value if isinstance(value, dict) else dict(unparsed=value)


def analyze(tool, args):
    name = str(tool or "unknown").lower().replace("file/", "")
    command = args.get("command", args.get("cmd", ""))
    command = command if isinstance(command, str) else ""
    path = args.get("file_path", args.get("filePath", args.get("path")))
    path = path if isinstance(path, str) else None
    family, complete = "unknown", True
    targets = [dict(kind="file", value=path)] if path else []
    if name in ("read", "read_file", "glob", "grep", "list_dir", "read_image", "working_directory"):
        family = "read"
    elif name in ("edit", "write", "write_file", "apply_patch", "multiedit"):
        family = "edit"
    elif name in ("todo_write", "todo/write", "todowrite"):
        family = "plan_request"
    elif name in ("pwsh", "powershell", "shell", "bash", "cmd", "exec_command"):
        family, complete = "shell", False
        simple = not any(s in command for s in ("\n", "`", "$", "&&", "||", "|", ";", " -c ", " -Command "))
        if re.search(r"(?:pytest|unittest|npm\s+test|cargo\s+test|node\s+--(?:test|check))\b", command, re.I):
            family, complete = "verify", simple
            targets.extend(dict(kind="file", value=p) for p in re.findall(r"(?<![\w.])([\w./\\-]+\.(?:py|js|mjs|cjs|ts))\b", command))
        elif re.match(r"\s*(?:Get-Content|Get-ChildItem|Select-String|ls|cat|rg|git\s+(?:status|diff))\b", command, re.I):
            family, complete = "read", simple
        urls = re.findall(r"https?://[^\s\"'<>`]+", command)
        if urls and re.search(r"Invoke-WebRequest|Invoke-RestMethod|curl(?:\.exe)?|requests\.|urllib", command, re.I):
            family, complete = "probe", simple
            for url in urls:
                u = urlsplit(url.rstrip(");,"))
                targets.append(dict(kind="endpoint", value=u.scheme + "://" + u.netloc + u.path))
    fingerprint = digest(dict(tool=name, arguments=args))
    # Exact arguments (including auth/body) must match before probe/error loops fold.
    key = digest(dict(family=family, targets=targets, operation=fingerprint if family != "read" else targets or fingerprint))
    return dict(tool=tool or "unknown", family=family, parse_complete=complete, targets=targets,
                operation_fingerprint=fingerprint, merge_key=key, command_excerpt=command[:600] or None,
                verification_key=digest(dict(tool=name, command=command)) if family == "verify" and complete else None)


def output_of(data):
    msg = data.get("message") if isinstance(data.get("message"), dict) else {}
    primary = None
    for container, keys in ((data, ("output", "stdout", "result", "content")), (msg, ("content", "text"))):
        for k in keys:
            if container.get(k) is not None:
                primary = text_of(container[k])
                break
        if primary is not None:
            break
    primary = text_of(data.get("error")) if primary is None else primary
    stderr = text_of(data.get("stderr", msg.get("stderr")))
    return primary + ("\n[stderr]\n" + stderr if stderr else "")


def result_facts(data, analysis):
    msg = data.get("message") if isinstance(data.get("message"), dict) else {}
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    output = output_of(data)
    codes = [v for v in (data.get("exit_code"), data.get("exitCode"), meta.get("exit_code"), meta.get("exitCode")) if type(v) is int]
    runtime = analysis.get("family") in ("shell", "verify", "probe") or analysis.get("compression_role") in ("run", "probe")
    if runtime:
        codes.extend(int(m[1]) for m in EXIT.finditer(output))
    native_error = any(c.get(k) is True for c in (data, msg) for k in ("isError", "is_error"))
    status = meta.get("status")
    execution = dict(state="returned_error" if native_error or any(c != 0 for c in codes) else "returned_no_error" if codes or any(c.get(k) is False for c in (data, msg) for k in ("isError", "is_error")) else "returned_unknown",
                     exit_codes=list(dict.fromkeys(codes)), native_error=native_error)
    if status in ("cancelled", "canceled", "denied", "rejected"):
        execution["state"] = status
    diagnostics = []
    if runtime:
        for i, line in enumerate(output.splitlines(), 1):
            if DIAGNOSTIC.search(line):
                diagnostics.append(dict(line=i, text=line, signature=digest(line.strip())))
    http = [int(m[1]) for m in HTTP.finditer(output)] if runtime or analysis.get("family") == "unknown" else []
    if not http and analysis.get("family") == "probe":
        http = [int(m[1]) for m in re.finditer(r"(?im)^\s*([1-5]\d{2})(?:\s+(?:OK|Forbidden|Unauthorized|Not Found|Found|Moved|Too Many Requests)\b|\s*$)", output)]
    observations = []
    if http:
        observations.append(dict(kind="http_status", trajectory=http, goal_meaning="unknown"))
    if diagnostics:
        observations.append(dict(kind="diagnostics", items=diagnostics))
    if runtime and (PASSED.search(output) or FAILED.search(output)):
        observations.append(dict(kind="test_summary", passed=[int(m[1]) for m in PASSED.finditer(output)], failed=[int(m[1]) for m in FAILED.finditer(output)], coverage_basis="reported_output_not_independent_goal_verification"))
    diffs = []
    for d in meta.get("diffs", []) if isinstance(meta.get("diffs"), list) else []:
        if isinstance(d, dict):
            old, new = d.get("oldText"), d.get("newText")
            detail = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), fromfile="recorded-before", tofile="recorded-after", n=2)) if isinstance(old, str) and isinstance(new, str) and len(old) + len(new) < 1000000 else wire(d)
            diffs.append(dict(path=d.get("path", meta.get("path")), native=excerpt(detail, 1800, salient=NEVER), _private_full_text=detail,
                              basis="native_result_metadata", symbol=None, coverage_basis="recorded_diff_only"))
    if diffs:
        observations.append(dict(kind="file_change", diffs=diffs))
    # Unknown commands' outputs can contain documentation/code. Don't invent failures.
    issue = native_error or any(c != 0 for c in codes) or bool(diagnostics) or (runtime and any(int(m[1]) > 0 for m in FAILED.finditer(output)))
    http_issue = bool(http and any(c >= 400 for c in http))
    return dict(execution=execution, observations=observations, output=excerpt(output, salient=DIAGNOSTIC if diagnostics else HTTP if http else NEVER),
                observed_issue=issue, http_non_2xx_observed=http_issue, diagnostic_signatures=list(dict.fromkeys(d["signature"] for d in diagnostics)),
                goal_verification="unknown", diffs=diffs)
