"""Four-lane deterministic branch comparison; absent evidence stays absent."""
import json
import hashlib
import os
from pathlib import Path
from distiller.signals import wire,digest
from translator.usage_ledger import normalize,FIELDS
from translator.verification import assess
from trusted_readers import BranchConflict


def _path(value,workspace):
    value=os.path.normcase(os.path.realpath(os.path.join(workspace,value)))
    try:
        rel=os.path.relpath(value,os.path.realpath(workspace))
        if rel!='..' and not rel.startswith('..'+os.sep):return rel.replace('\\','/')
    except ValueError:pass
    return value.replace('\\','/')


def side(service,tid):
    rt=service.store.tasks;t=rt.task(tid);request=t.get('branch_build_request_id')
    if not request:raise BranchConflict('comparison_requires_anchor_branch_task')
    op=service._load(request);manifest=op['bundle']['manifest'];meta=service.store.get_session(tid)
    exported=rt.export(tid);calls=exported['calls'];runs=exported['runs'];workspace=op['workspace_dir']
    actual={};errors=[]
    for c in calls:
        if not c.get('pre',{}).get('allow') or not c.get('done'):continue
        args=c.get('tool_input') or {};name=c.get('tool_name','').replace('\\','/').split('/')[-1]
        if name in ('edit','write','write_file','edit_file','apply_patch','delete','move','rename') and isinstance(args,dict):
            for k in ('path','file_path','filename','target','destination','source'):
                if isinstance(args.get(k),str):actual[_path(args[k],workspace)]=dict(state='observed_only',evidence='completed_structured_write_call_not_acceptance')
        result=c.get('result')
        if isinstance(result,dict) and result.get('is_error') is True:errors.append(dict(call_id=c['call_id'],kind='native_tool_error'))
    snapshot=None;facts=None;usage=[]
    # Only sources internally bound to this child task can supply its new facts.
    candidates=[(s,e) for s,e in service.readers.sources.items() if e.get('parent_task_id')==tid]
    for source_id,entry in candidates if len(candidates)==1 else []:
        source,db,key=service.readers._open(source_id)
        try:
            scope=entry.get('scope_id')
            scopes=db.execute('SELECT DISTINCT scope FROM snapshots LIMIT 2').fetchall() if not scope else []
            if not scope and len(scopes)!=1:continue
            scope=scope or scopes[0][0]
            rows=db.execute('SELECT body,hash FROM snapshots WHERE scope=? ORDER BY seq DESC,ordinal DESC LIMIT 1',(scope,)).fetchone()
            if not rows:continue
            snapshot=service.readers._checked(rows,'branch_snapshot');facts=service.readers._checked(db.execute("SELECT body,hash FROM reader_facts WHERE snapshot_id=? AND revision='reader-facts/v1'",(snapshot['snapshot_id'],)).fetchone(),'branch_facts')
            for row in db.execute('SELECT body FROM reader_usage WHERE run=? AND observed_seq<=?',(snapshot['identity']['tree_run_id'],snapshot['identity']['semantic_seq'])):usage.append(json.loads(row[0]))
            break
        finally:db.close()
    effective=t.get('control_contract',manifest['frozen_contract'])
    criteria=effective.get('acceptance') or []
    criteria_shape_ok=isinstance(criteria,list) and all(isinstance(x,dict) and isinstance(x.get('id'),str) for x in criteria)
    if not criteria_shape_ok:criteria=[]
    assessments={x['criterion_id']:x['state'] for x in assess(snapshot,facts)['criteria']} if snapshot else {}
    criterion_rows=[]
    for criterion in criteria:
        ident=criterion['id'];state='verified' if assessments.get(ident)=='verified' else 'not_assessed'
        if snapshot and (snapshot.get('contract') or {}).get('version')==effective.get('version') and state!='verified':
            refs=set()
            for node in snapshot['tree']['nodes']:
                v=node.get('verification') or {}
                if v.get('criterion_id')==ident:refs.update(v.get('evidence_refs',[]))
            observed=[o for o in facts['tool_outcomes'] if refs&set(o['source_refs'])]
            if observed:
                state='failed' if any(o['diagnostic_observed'] or o['http_non_2xx'] or any(c!=0 for c in o['execution'].get('exit_codes',[])) for o in observed) else 'observed_only'
        elif snapshot and (snapshot.get('contract') or {}).get('version')!=effective.get('version'):state='not_assessed'
        criterion_rows.append(dict(criterion_id=ident,text=criterion.get('text',''),state=state))
    criteria=criterion_rows
    if facts:
        for x in facts['artifacts']:actual[_path(x['path'],workspace)]=dict(state='observed_only',evidence='native_diff_not_goal_verification')
    latest=rt.data('runs',t['run_ids'][-1]) if t['run_ids'] else None
    inflight=rt.controls.state(tid)['unconfirmed_inflight'] if latest and latest['state']=='active' else None
    missing=any(x['usage']['status']!='reported' for x in usage)
    totals={k:sum(x['usage'][k] for x in usage) if usage and not missing and all(x['usage'].get(k) is not None for x in usage) else None for k in FIELDS}
    try:
        from continuation_build import _no_links
        path=Path(op['manifest_path']);_no_links(path)
        integrity='verified' if hashlib.sha256(path.read_bytes()).hexdigest()==op.get('manifest_sha256') else 'manifest_integrity_error'
    except (ValueError,OSError):integrity='manifest_missing_or_unsafe'
    normalized_contract=dict(effective,protected_paths=sorted(_path(p,workspace) for p in effective.get('protected_paths',[])))
    return dict(task_id=tid,premise=dict({k:manifest[k] for k in ('parent_anchor_id','source_snapshot_id','cutoff_seq','restore_level')},contract_version=effective.get('version'),contract_digest=digest(normalized_contract)),
        integrity=integrity,
        completeness=dict(lifecycle=t['lifecycle'],as_of_seq=snapshot['identity']['semantic_seq'] if snapshot else None,
            unconfirmed_inflight=inflight,manifest_integrity=integrity,semantic_source_status='available' if snapshot else 'not_available',usage_completeness='reported_jobs_fields_missing' if usage and not missing and any(v is None for v in totals.values()) else 'complete' if usage and not missing else 'missing_or_partial'),
        files=actual,criteria=criteria,criteria_status='unsupported_contract_shape' if not criteria_shape_ok else 'configured' if criteria else 'unconfirmed',
        ruled_out_attempts=snapshot.get('memory',{}).get('ruled_out_attempts',[]) if snapshot else None,
        unresolved_issues=facts['unresolved_issues'] if facts else None,observed_native_errors=errors,
        inherited_ruled_out=manifest['brief']['sections'][2]['content'],
        costs=dict(work_agent=dict(tool_calls=len(calls),elapsed_ms=None,failed_calls=len(errors) if calls and all(c.get('done') and isinstance(c.get('result'),dict) and type(c['result'].get('is_error')) is bool for c in calls) else None),
                   assistant=dict(tokens=totals,attempts=len(usage) if usage else None,cost=None,missing_not_zero=True)))


def compare(service,left,right):
    a=side(service,left);b=side(service,right)
    differences=[k for k in a['premise'] if a['premise'][k]!=b['premise'][k]]
    if a['integrity']!='verified' or b['integrity']!='verified':differences.append('manifest_integrity')
    keys=sorted(set(a['files'])|set(b['files']))
    ckeys=sorted({x['criterion_id'] for x in a['criteria']+b['criteria']})
    def criterion(s,k):return next((x for x in s['criteria'] if x['criterion_id']==k),None)
    def signature(x):return wire(x)
    def diff(field):
        if a[field] is None or b[field] is None:return dict(left_only=None,right_only=None,status='source_missing')
        aa={signature(x):x for x in a[field]};bb={signature(x):x for x in b[field]}
        return dict(left_only=[aa[k] for k in sorted(aa.keys()-bb.keys())],right_only=[bb[k] for k in sorted(bb.keys()-aa.keys())],status='observed')
    return dict(schema='humanloop.branch-compare/v1',model_calls=0,automatic_ranking=False,
        premise=dict(comparable=not differences,differences=differences,label='同前提；进度完整性仍需分别核对' if not differences else '非同前提，仅供参考，不自动排名',left=a['premise'],right=b['premise'],left_completeness=a['completeness'],right_completeness=b['completeness']),
        changes=dict(left_criteria_status=a['criteria_status'],right_criteria_status=b['criteria_status'],files=[dict(path=k,presence='both' if k in a['files'] and k in b['files'] else 'left_only' if k in a['files'] else 'right_only',left=a['files'].get(k),right=b['files'].get(k)) for k in keys],
                     criteria=[dict(criterion_id=k,left=criterion(a,k),right=criterion(b,k)) for k in ckeys]),
        dead_ends_and_errors=dict(ruled_out=diff('ruled_out_attempts'),unresolved=diff('unresolved_issues'),left_native_errors=a['observed_native_errors'],right_native_errors=b['observed_native_errors']),
        costs=dict(left=a['costs'],right=b['costs']),left_task_id=left,right_task_id=right)
