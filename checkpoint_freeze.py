"""Frozen continuation input, separate from mutable checkpoint approval state."""
import copy
import hashlib
import json
from functools import wraps


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def serialized_checkpoint(fn):
    @wraps(fn)
    def wrapped(store, *args, **kwargs):
        # Same lock/transaction order as TaskRuntime.pre and Planning.task_atomic.
        # Do not wait for results while holding this lock: outstanding writers
        # cause an explicit retry, allowing post() to settle after we release it.
        with store.tasks.tx():
            return fn(store, *args, **kwargs)
    return wrapped


def outstanding_writers(store, sid):
    from store import classify_tool
    rows = store.tasks.db.execute('SELECT id,data FROM calls WHERE task=?', (sid,)).fetchall()
    return [r['id'] for r in rows if not json.loads(r['data']).get('done')
            and not json.loads(r['data']).get('control')
            and classify_tool(json.loads(r['data']).get('tool_name', ''), ()) != 'readonly']


def freeze_context(store, sid, card, manifest):
    meta = store.get_session(sid)
    row = store.tasks.row('tasks', sid)
    task = store.tasks.task(sid) if row else None
    run = store.tasks.data('runs', task['run_ids'][-1]) if task and task['run_ids'] else None
    cutoff = card['event_seq'] - 1
    events = store.read_events(sid, upto_seq=cutoff)
    context = dict(schema='continuation-freeze-1', source_task_id=sid,
                   checkpoint_id=card['card_id'], captured_at=card['created_at'],
                   objective=task['objective'] if task else meta.get('title', ''),
                   title=task.get('title', meta.get('title', '')) if task else meta.get('title', ''),
                   workspace_dir=manifest.get('workspace_dir'),
                   objective_source='task.objective' if task else 'session.title',
                   contextual_input_refs=copy.deepcopy(task.get('contextual_input_refs', [])) if task else [],
                   workflow=copy.deepcopy(meta.get('workflow')),
                   run_id=run['run_id'] if run else None, epoch=run['epoch'] if run else None,
                   event_cutoff=cutoff, event_prefix_sha256=digest(events),
                   workspace_manifest_sha256=digest(manifest),
                   admission_boundary='bridge_lock', external_writers_quiescent=False,
                   writer_tracking='task_calls' if task else 'legacy_untracked',
                   limitations=['external_writers_not_proven_quiescent'] + ([] if task else ['legacy_calls_not_tracked']))
    return context


def read_frozen_context(store, sid, cid, verify_blobs=True):
    """Never reconstruct missing historical fields from a live parent task."""
    try:
        card = store.get_card(sid, cid)
    except (OSError, ValueError):
        return dict(status='incomplete', context=None, issues=['unreadable_checkpoint_card'],
                    standard_continuation_allowed=False)
    context = card.get('continuation_freeze')
    if not context:
        return dict(status='legacy_incomplete', context=None,
                    issues=['missing_frozen_context'], standard_continuation_allowed=False)
    if not isinstance(context, dict):
        return dict(status='incomplete', context=None, issues=['invalid_frozen_context'],
                    standard_continuation_allowed=False)
    context = copy.deepcopy(context)
    issues = []
    if not card.get('freeze_finalized'):
        issues.append('freeze_not_finalized')
    if digest(context) != card.get('continuation_freeze_sha256'):
        issues.append('frozen_context_hash_mismatch')
    try:
        manifest = store.get_snapshot_manifest(sid, cid)
    except (OSError, ValueError):
        manifest = None
        issues.append('unreadable_workspace_manifest')
    if manifest is not None and not isinstance(manifest, dict):
        manifest = None
        issues.append('invalid_workspace_manifest')
    if digest(manifest) != context.get('workspace_manifest_sha256'):
        issues.append('workspace_manifest_hash_mismatch')
    cutoff = context.get('event_cutoff')
    if type(cutoff) is not int or cutoff < 0:
        issues.append('invalid_event_cutoff')
    elif digest(store.read_events(sid, upto_seq=cutoff)) != context.get('event_prefix_sha256'):
        issues.append('event_prefix_hash_mismatch')
    quality = (manifest or {}).get('quality', {})
    if not isinstance(quality, dict): quality = {}
    if not quality.get('capture_available'):
        issues.append('snapshot_unavailable')
    if not quality.get('declared_scope_complete'):
        issues.append('incomplete_workspace_scope')
    if quality.get('capture_consistency') != 'matched_two_passes':
        issues.append('workspace_changed_or_unchecked')
    if verify_blobs:
        files = (manifest or {}).get('files', {})
        if not isinstance(files, dict):
            files = {}
            issues.append('invalid_file_inventory')
        for path, entry in files.items():
            try:
                data = store.read_blob(entry['sha256'])
                if len(data) != entry['size'] or hashlib.sha256(data).hexdigest() != entry['sha256']:
                    issues.append('blob_hash_mismatch:' + path)
            except (OSError, ValueError, KeyError, TypeError):
                issues.append('blob_missing_or_invalid:' + path)
    return dict(status='ready_with_limitations' if not issues else 'incomplete', context=context,
                issues=issues, limitations=context.get('limitations', []),
                quality=quality, excluded=quality.get('excluded', []),
                standard_continuation_allowed=not issues, restore_verified=False)
