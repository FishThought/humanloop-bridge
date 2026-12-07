# coding: utf-8
"""Conservative goal verification; model labels and exit zero alone never suffice."""


def assess(snapshot,facts):
    task=snapshot.get('task',{});contract=task.get('contract') or snapshot.get('contract')
    confirmed=bool(contract and (contract.get('confirmed_at') is not None or contract.get('origin')=='experiment_counterfactual'))
    criteria=task.get('acceptance',contract.get('acceptance',[])) if confirmed else []
    results=[]
    for criterion in criteria:
        ident=criterion['id'];accepted=[];expired=False
        for node in snapshot['tree']['nodes']:
            v=node.get('verification')
            if not v or v.get('criterion_id')!=ident or node.get('outcome_basis')!='matched_verification':continue
            scope=v.get('verification_scope');target=v.get('target_version')
            files=[a for a in facts['artifacts'] if a['path']==scope]
            outcomes=[o for o in facts['tool_outcomes'] if set(o['source_refs'])&set(v.get('evidence_refs',[]))]
            good=[o for o in outcomes if o['execution'].get('exit_codes')==[0] and not o['diagnostic_observed'] and not o['http_non_2xx']]
            # A diff fragment hash is not a full file version. Unknown means gray.
            matched=[a for a in files if a.get('version_kind')=='full_file_sha256' and a.get('content_sha256')==target]
            if good and len(good)==len(outcomes) and matched and all(a['seq']<=max(o['seq'] for o in good) for a in files):accepted+=v['evidence_refs']
            elif good and files and any(a['seq']>max(o['seq'] for o in good) for a in files):expired=True
        results.append(dict(criterion_id=ident,text=criterion.get('text',''),state='verified' if accepted else 'expired' if expired else 'unverified',evidence_refs=sorted(set(accepted)),
                            reason=None if accepted else 'later_artifact_change' if expired else 'independent_matching_version_evidence_missing'))
    return dict(criteria_status='confirmed' if confirmed else 'unconfirmed',contract_origin=contract.get('origin') if contract else None,
                verified=sum(x['state']=='verified' for x in results),total=len(results) if confirmed else None,criteria=results,
                authority='deterministic_lightweight_not_delivery_inspector')
