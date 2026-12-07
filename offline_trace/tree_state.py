"""A read-only semantic projection state machine; grants no execution authority."""
import copy
from .dataset import wire, sha


class PatchError(ValueError):
    pass


class TreeState:
    def __init__(self, scope, goal_id="goal"):
        self.scope, self.version = scope, 0
        self.nodes = {goal_id: dict(id=goal_id, kind="goal", parent=None, title="分析主题，不代表获批", refs=[])}
        self.applied = {}
        self.versions = {0: copy.deepcopy(self.nodes)}

    def snapshot(self, version):
        if version not in self.versions:
            raise PatchError("unknown_version")
        return copy.deepcopy(self.versions[version])

    def apply(self, patch, batch_id, request_hash, visible_ids, editable_ids):
        if not isinstance(patch, dict) or set(patch) != {"scope", "batch_id", "request_hash", "base_version", "analyzer_version", "ops"}:
            raise PatchError("invalid_envelope")
        if patch["scope"] != self.scope or patch["batch_id"] != batch_id or patch["request_hash"] != request_hash:
            raise PatchError("scope_or_request_mismatch")
        key = batch_id + ":" + request_hash
        digest = sha(wire(patch))
        if key in self.applied:
            if self.applied[key]["digest"] != digest:
                raise PatchError("idempotency_conflict")
            return dict(self.applied[key]["result"], replayed=True)
        if type(patch["base_version"]) is not int or patch["base_version"] != self.version:
            raise PatchError("stale_version")
        if not isinstance(patch["analyzer_version"], str) or not patch["analyzer_version"] or len(patch["analyzer_version"]) > 120:
            raise PatchError("invalid_analyzer_version")
        ops = patch["ops"]
        if not isinstance(ops, list) or not 1 <= len(ops) <= 30:
            raise PatchError("invalid_ops")
        working = copy.deepcopy(self.nodes)
        visible, editable = set(visible_ids), set(editable_ids)
        for op in ops:
            if not isinstance(op, dict) or op.get("op") not in ("open_attempt", "close_attempt", "upsert_cluster"):
                raise PatchError("unsupported_operation")
            closing = op["op"] == "close_attempt"
            required = {"op", "id", "refs", "status"} if closing else {"op", "id", "parent", "title", "refs"}
            if set(op) != required:
                raise PatchError("invalid_operation_fields")
            ident = op["id"]
            if not isinstance(ident, str) or not ident or len(ident) > 120:
                raise PatchError("invalid_node_id")
            refs = op["refs"]
            if not isinstance(refs, list) or not refs or len(refs) > 100 or any(not isinstance(r, str) or r not in visible or r not in editable for r in refs):
                raise PatchError("invalid_evidence")
            old = working.get(ident)
            if not closing and old and old["refs"] and any(r not in editable for r in old["refs"]):
                raise PatchError("stable_prefix_locked")
            if closing:
                if not old or old["kind"] != "attempt" or op["status"] not in ("open", "blocked", "switched", "unknown"):
                    raise PatchError("invalid_attempt_transition")
                # Append a status observation; never rewrite the old title, parent or earlier version.
                old.setdefault("status_history", []).append(dict(version=self.version + 1, status=op["status"], refs=list(refs)))
                old.update(status=op["status"], refs=list(dict.fromkeys(old["refs"] + refs)))
                continue
            title = op["title"]
            if not isinstance(title, str) or not title.strip() or len(title) > 180:
                raise PatchError("invalid_title")
            if not isinstance(op["parent"], str):
                raise PatchError("invalid_parent")
            parent = working.get(op["parent"])
            kind = "attempt" if op["op"] == "open_attempt" else "cluster"
            if parent is None or parent["kind"] not in (("goal",) if kind == "attempt" else ("goal", "attempt")):
                raise PatchError("invalid_parent")
            if old and (kind == "attempt" or old["kind"] != kind or old["parent"] != op["parent"]):
                raise PatchError("node_identity_conflict")
            working[ident] = dict(id=ident, kind=kind, parent=op["parent"], title=title,
                                  refs=list(dict.fromkeys(refs)), status="open", origin="analysis_not_fact")
            if kind == "attempt":
                working[ident]["status_history"] = [dict(version=self.version + 1, status="open", refs=list(refs))]
        for ident in working:
            seen, node = set(), ident
            while node is not None:
                if node in seen:
                    raise PatchError("cycle")
                seen.add(node)
                node = working[node]["parent"]
        self.nodes, self.version = working, self.version + 1
        self.versions[self.version] = copy.deepcopy(working)
        result = dict(version=self.version, nodes=len(working), replayed=False)
        self.applied[key] = dict(digest=digest, result=result)
        return result
