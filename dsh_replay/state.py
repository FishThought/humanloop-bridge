"""Conservative prefix projections. References, not copies of large outputs."""
import copy

from . import REDUCER_VERSION


def initial(partial=False):
    return dict(version=REDUCER_VERSION, as_of_seq=None, prior_state_unknown=partial,
                turn=None, step=None, turn_status=None, step_status=None,
                messages=[], surface_changes=[], calls={}, anonymous_calls=[],
                unmatched_results=[], jobs={}, anonymous_jobs=[], todos=None,
                plan=None, model_selection=None, last_request_header=None,
                compactions=[], unknown_types={}, projection_gaps=[])


def data_of(event):
    data = event.get("data")
    return data if isinstance(data, dict) else {}


def call_id(data):
    message = data.get("message")
    message = message if isinstance(message, dict) else {}
    source = message.get("source")
    source = source if isinstance(source, dict) else {}
    value = data.get("callId") or message.get("toolCallId") or source.get("callId")
    return value if isinstance(value, str) and value else None


def apply(state, event):
    """Mutates an exclusively-owned state. Never executes tool arguments."""
    seq, kind, data = event["seq"], event.get("type", "unknown"), data_of(event)
    state["as_of_seq"] = seq
    if kind in ("turn/start", "step/start"):
        if "turn" in data:
            state["turn"] = data["turn"]
        if kind == "turn/start":
            state.update(step=None, turn_status="started", step_status=None)
        else:
            state.update(step=data.get("step"), step_status="started")
    elif kind in ("turn/end", "step/end"):
        state["turn_status" if kind == "turn/end" else "step_status"] = "ended"
    elif kind == "tool/call":
        cid = call_id(data)
        if cid is None:
            state["anonymous_calls"].append(seq)
        else:
            group = state["calls"].setdefault(cid, dict(call_seqs=[], result_seqs=[], state="pending"))
            group["call_seqs"].append(seq)
            group["state"] = ("ambiguous" if len(group["call_seqs"]) != 1 or group["result_seqs"]
                              else "pending")
    elif kind == "tool/result":
        cid = call_id(data)
        if cid is None:
            state["unmatched_results"].append(seq)
        else:
            group = state["calls"].setdefault(cid, dict(call_seqs=[], result_seqs=[], state="unmatched"))
            group["result_seqs"].append(seq)
            if len(group["call_seqs"]) == 1 and len(group["result_seqs"]) == 1 and group["call_seqs"][0] < seq:
                group["state"] = "returned"  # Not a claim that execution or the task succeeded.
            else:
                group["state"] = "ambiguous" if group["call_seqs"] else "unmatched"
    elif kind in ("job/registered", "job/settled"):
        jid = data.get("jobId")
        if not isinstance(jid, str) or not jid:
            state["anonymous_jobs"].append(seq)
        else:
            group = state["jobs"].setdefault(jid, dict(registered=[], settled=[], state="unknown"))
            group["registered" if kind == "job/registered" else "settled"].append(seq)
            if len(group["registered"]) == 1 and not group["settled"]:
                group["state"] = "pending"
            elif (len(group["registered"]) == len(group["settled"]) == 1
                  and group["registered"][0] < group["settled"][0]):
                group["state"] = "settled"
            else:
                group["state"] = "ambiguous_or_unmatched"
    elif kind == "todo/write":
        # Keep the whole native data; don't treat todo_write *requests* as committed todos.
        state["todos"] = dict(seq=seq, data=copy.deepcopy(data))
    elif kind == "plan/mode":
        state["plan"] = dict(seq=seq, data=copy.deepcopy(data))
    elif kind == "model/selection":
        state["model_selection"] = dict(seq=seq, data=copy.deepcopy(data))
    elif kind == "request/header":
        state["last_request_header"] = seq
    elif kind == "compaction/summary":
        state["compactions"].append(seq)
    elif kind not in ("user/message", "assistant/message", "system/message"):
        counts = state["unknown_types"]
        key = kind if isinstance(kind, str) else "invalid_type"
        counts[key] = counts.get(key, 0) + 1

    # Surface operations are top-level in real dsh logs, not data.surfaceOp.
    if "surfaceOp" in event:
        operation = event["surfaceOp"]
        state["surface_changes"].append(dict(seq=seq, operation=copy.deepcopy(operation)))
        if operation == "append":
            state["messages"].append(seq)
        else:
            state["projection_gaps"].append(dict(seq=seq, kind="unsupported_surface_operation"))
    elif kind in ("user/message", "assistant/message", "system/message"):
        state["projection_gaps"].append(dict(seq=seq, kind="message_without_surface_operation"))
    return state
