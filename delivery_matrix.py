"""Deterministic, two-axis delivery report. It never changes a task lifecycle."""
import json
import re
from contracts import digest,ContractError


def project_delivery(runtime,tid):
    with runtime.store.lock:
        contract=runtime.contracts.current(tid)
        t=runtime.task(tid);h=runtime.data('hosts',t['host_key'])
        rows=runtime.db.execute('SELECT id,data FROM calls WHERE task=?',(tid,)).fetchall()
        calls=[dict(call_id=x['id'],**json.loads(x['data'])) for x in rows]
        cut=runtime.store.get_session(tid)['next_seq']-1
        cards=runtime.store.list_cards(tid)[-50:]
    receipts=runtime.verification.list(tid)['receipts']
    with runtime.store.lock:
        now=runtime.data('hosts',runtime.task(tid)['host_key'])
        if (now.get('active_run_id'),now['activation_epoch'],runtime.contracts.current(tid)['version'],runtime.store.get_session(tid)['next_seq']-1)!=(h.get('active_run_id'),h['activation_epoch'],contract['version'],cut):
            raise ContractError('matrix.snapshot_changed_retry',409)
    criteria=[]
    for item in contract['items']:
        matches=[r for r in receipts if r['criterion_id']==item['criterion_id'] and r['criterion_definition_hash']==item['definition_hash']
                 and r['run_id']==h.get('active_run_id') and r['epoch']==h['activation_epoch']]
        valid=[r for r in matches if r['supports_criterion'] and r['validity']=='valid']
        status='verified' if valid else 'stale' if any(r['validity']=='stale' for r in matches) else 'observed_only' if matches else 'not_assessed'
        criteria.append(dict(criterion_id=item['criterion_id'],definition_hash=item['definition_hash'],text=item['text'],
                             status=status,kind=item['kind'],receipt_refs=[x['receipt_id'] for x in matches],
                             gap=None if valid else 'no_current_matching_verification_receipt'))
    # A concrete structured native result is observable. General model prose is not a deterministic claim parser.
    observations=[dict(call_id=x['call_id'],status='observed_only',done=x['done']) for x in calls[-30:]]
    claims=[]
    for card in cards:
        for text in card.get('verified_facts',[]):
            if not isinstance(text,str):continue
            claim=dict(text=text[:2000],source_ref='card:'+card['card_id'],status='insufficient_evidence',evidence_refs=[])
            match=re.fullmatch(r'criterion:([A-Za-z0-9_-]{1,80}):passed',text)
            if match:
                item=next((i for i in contract['items'] if i['criterion_id']==match[1]),None)
                rs=[r for r in receipts if item and r['criterion_id']==item['criterion_id'] and r['criterion_definition_hash']==item['definition_hash']
                    and r['kind']=='execution_verification' and r['validity']=='valid' and r['run_id']==h.get('active_run_id')
                    and r.get('result_seq') is not None and r['result_seq']<=card['event_seq']]
                if any(r['supports_criterion'] for r in rs):claim['status']='supported'
                elif any(r['execution_result'].get('recognized_summary') and not r['execution_result']['passed'] and all(r['scope_quality'].values()) for r in rs):claim['status']='contradicted'
                claim['evidence_refs']=[r['receipt_id'] for r in rs]
            claims.append(claim)
        if card.get('claimed_outcome')=='completed':
            claims.append(dict(text='模型自报完成',source_ref='card:'+card['card_id'],status='insufficient_evidence',
                               evidence_refs=[],gap='overall_completion_is_not_deterministically_inferred'))
    confirmed=contract['status']=='confirmed'
    return dict(schema_revision=1,report_identity=dict(task_id=tid,run_id=h.get('active_run_id'),epoch=h['activation_epoch'],
                contract_version=contract['version'],cut=cut,artifact_manifest_digest=digest([r['receipt_hash'] for r in receipts]),
                pending=sum(not x['done'] for x in calls),unconfirmed=sum(bool(x.get('unconfirmed_inflight')) for x in calls)),
                claims=claims,claim_parser='criterion:<id>:passed; other prose remains insufficient_evidence',observations=observations,
                criteria=criteria,criteria_status='confirmed' if confirmed else 'unconfirmed',
                verified_count=sum(x['status']=='verified' for x in criteria) if confirmed else None,
                total_count=len(criteria) if confirmed else None,model_calls=0,changes_task_state=False)
