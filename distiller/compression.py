# -*- coding: utf-8 -*-
"""Operator projection: original HumanLoop-style loop folding with raw ownership."""
import copy

from .signals import digest


def _key(block):
    calls = [a for a in block["actions"] if a["record_kind"] == "call"]
    if block["kind"] in ("boundary", "instruction", "plan_change", "plan_request", "result_observation"):
        return None
    keys = {a["analysis"].get("compression_key") for a in calls}
    if len(keys) == 1 and None not in keys:
        return next(iter(keys))
    return None


def project(engine):
    """Recompute a small view over immutable canonical rows; no source mutation."""
    groups, current = [], None
    for block in engine.blocks:
        if block["hidden"]:
            continue
        key = _key(block)
        calls = sum(a["record_kind"] == "call" for a in block["actions"])
        boundary = block["kind"] in ("boundary", "instruction", "plan_change", "plan_request", "result_observation")
        if not calls and block["kind"] == "narrative" and current is not None and current["scope"] == block["scope"] and current["member_count"] < 32:
            current["members"].append(block)
            current["member_count"] += 1
            continue
        # Narration without a new call stays inside the open collection unless its
        # explicit pivot sealed the canonical group. Preserve it as its own member.
        compatible = (current is not None and not boundary and key is not None and current["key"] == key
                      and current["scope"] == block["scope"] and current["call_count"] + calls <= engine.max_actions
                      and current["member_count"] < 32)
        new_paths = {p for a in block["actions"] if a["record_kind"] == "call" for p in a["analysis"].get("literal_paths", [])}
        old_paths = {p for b in current["members"] for a in b["actions"] if a["record_kind"] == "call" for p in a["analysis"].get("literal_paths", [])} if current else set()
        if old_paths and len(old_paths | new_paths) > engine.max_group_targets:
            compatible = False
        if compatible:
            current["members"].append(block)
            current["call_count"] += calls
            current["member_count"] += 1
        else:
            current = dict(key=key, scope=block["scope"], call_count=calls, member_count=1, members=[block], forced_boundary=boundary)
            groups.append(current)
            if boundary:
                current = None
    result = []
    cache = getattr(engine, "_compact_projection_cache", None)
    if cache is None:
        cache = engine._compact_projection_cache = {}
    for i, group in enumerate(groups):
        members = group["members"]
        closed = (group["forced_boundary"] or i < len(groups)-1) and all(b["state"] == "sealed" for b in members)
        signature = tuple((b["id"], b["revision"]) for b in members)
        if closed and signature in cache:
            result.append(cache[signature])
            continue
        rows = [a for b in members for a in b["actions"]]
        calls = [a for a in rows if a["record_kind"] == "call"]
        returns = [a for a in rows if a["record_kind"] == "result"]
        roles = {a["analysis"].get("compression_role") for a in calls}
        kind = "probe_loop" if roles == {"probe"} else "workspace_iteration" if roles and roles <= {"edit", "run", "script_build_run"} else "routine_reads" if roles == {"inspect"} else members[0]["kind"]
        failure_rows = [r for r in returns if r.get("observed_issue") or r.get("http_non_2xx_observed")]
        paths = list(dict.fromkeys(p for a in calls for p in a["analysis"].get("literal_paths", [])))
        routes = list(dict.fromkeys(p for a in calls for p in a["analysis"].get("route_families", [])))
        observations = [o for b in members for o in b["observations"]]
        trajectory = []
        for obs in observations:
            if obs["kind"] == "http_status":
                for code in obs["trajectory"]:
                    if trajectory and trajectory[-1]["code"] == code:
                        trajectory[-1]["count"] += 1
                        trajectory[-1]["source_refs"] += obs["source_refs"]
                    else:
                        trajectory.append(dict(code=code, count=1, source_refs=list(obs["source_refs"])))
        label = dict(probe_loop="接口探测循环", workspace_iteration="脚本修改/运行批", routine_reads="连续查阅").get(kind, members[0]["title"])
        title = label + (" · %d 次调用" % len(calls) if len(calls) > 1 else "")
        if paths: title += " · " + "、".join(paths[:2]) + (" 等 %d 个目标" % len(paths) if len(paths)>2 else "")
        if routes: title += " · " + routes[0]
        if failure_rows: title += " · %d 次诊断/非2xx观察" % len(failure_rows)
        g = dict(id="G" + members[0]["id"][1:], kind=kind, state="sealed" if closed else "open",
                 revision=sum(b["revision"] for b in members), title=title,
                 seq_range=[members[0]["seq_range"][0], max(b["seq_range"][1] for b in members)], scope=copy.deepcopy(group["scope"]),
                 member_block_ids=[b["id"] for b in members], owned_event_ids=[e for b in members for e in b["owned_event_ids"]],
                 call_count=len(calls), return_count=len(returns), paths=paths, routes=routes,
                 variant_count=len({a["analysis"]["operation_fingerprint"] for a in calls}),
                 failure_count=len(failure_rows), http_trajectory=trajectory,
                 operations=rows, observations=observations,
                 changes=[c for b in members for c in b["changes"]],
                 decision_cues=[c for b in members for c in b["decision_cues"]],
                 todo_delta=[c for b in members for c in b["todo_delta"]],
                 grouping_basis="operator_compression_not_semantic_intent",
                 sealed_sha256=None)
        if closed:g["sealed_sha256"]=digest({k:v for k,v in g.items() if k!='sealed_sha256'})
        if closed:cache[signature]=g
        result.append(g)
    return result
