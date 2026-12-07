"""Explicitly synthetic boundary material, never presented as observed user history."""
from pathlib import Path
from .dataset import wire


def records():
    def e(kind, **data):
        return dict(type=kind, data=data)
    return [
        e("turn/start", turn=1), e("step/start", turn=1, step=1),
        e("assistant/message", turn=1, step=1, message=dict(content=[dict(type="reasoning", text=" "),
           dict(type="text", text="Synthetic inspection only; Cookie: fake_cookie_one_123"),
           dict(type="tool-call", id="call-x", name="read", arguments='{"path":"a.py"}') ])),
        e("tool/call", turn=1, step=1, callId="call-x", name="read", arguments='{"path":"a.py"}'),
        e("tool/call", turn=1, step=1, callId="call-y", name="edit", arguments=dict(path="b.py")),
        e("tool/result", turn=1, step=1, message=dict(toolCallId="call-y", isError=False,
          content=[dict(type="text", text="changed")]), meta=dict(diffs=[dict(path="b.py", oldText="old", newText="new")], operation="edit")),
        e("step/start", turn=1, step=2),
        e("assistant/message", turn=1, step=2, message=dict(content=[dict(type="text", text="No reasoning block exposed.")])),
        e("tool/result", turn=1, step=1, message=dict(toolCallId="call-x", isError=False,
          content=[dict(type="text", text="ok")]), meta=dict(path="a.py", offset=2, lines=4, totalLines=80)),
        e("tool/result", turn=1, step=2, message=dict(toolCallId="arrived-first", isError=False, content="late ordering")),
        e("tool/call", turn=1, step=2, callId="arrived-first", name="read", arguments={}),
        e("tool/call", turn=1, step=2, callId="wait", name="hl_wait_decision", arguments={}),
        e("tool/result", turn=1, step=2, message=dict(toolCallId="wait", isError=True, content="Request timed out")),
        e("tool/call", turn=1, step=2, callId="duplicate", name="read", arguments={}),
        e("tool/call", turn=1, step=2, callId="duplicate", name="write", arguments={}),
        e("todo/write", turn=1, todos=[dict(content="Inspect", status="completed")]),
        e("compaction/summary", turn=1, summary="Synthetic summary is not original reasoning."),
        e("tool/result", turn=1, message=dict(isError=True, content="Missing ID; must not join by proximity")),
        e("future/unknown", turn=1, payload=dict(unrecognized="preserve raw")),
        e("turn/end", turn=1, reason=dict(kind="completed")),
        e("turn/start", turn=2),
        e("step/start", turn=2, step=1),
        e("assistant/message", turn=2, step=1, message=dict(content=[dict(type="reasoning", text="Long synthetic text " * 2000)])),
        e("tool/call", turn=2, step=1, callId="call-x", name="read", arguments={}),
        e("tool/result", turn=1, step=1, message=dict(toolCallId="call-x", isError=False, content="Late duplicate result after turn switch")),
        e("turn/end", turn=2, reason=dict(kind="completed")),
    ]


def write_fixtures(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    boundary = directory / "synthetic-boundaries.jsonl"
    boundary.write_bytes(b"".join(wire(dict(record, seq=i + 1)) + b"\n" for i, record in enumerate(records())))
    malformed = directory / "synthetic-malformed.jsonl"
    malformed.write_bytes(wire(dict(type="turn/start", data=dict(turn=1))) + b"\n{broken-json\n" +
                          wire(dict(type="turn/end", data=dict(turn=1))) + b"\n")
    return dict(boundary=boundary, malformed=malformed)
