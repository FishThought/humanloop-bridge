"""Host-owned assessment availability; absence of judgment is not alignment."""
import copy


def criteria_availability(packet):
    task=packet.get('task',{});contract=task.get('contract')
    if not contract:return 'absent'
    confirmed=bool((contract.get('origin')=='experiment_counterfactual' or contract.get('confirmed_at')) and
                   (task.get('acceptance') or task.get('boundaries')))
    return 'confirmed' if confirmed else 'unconfirmed'


def normalize_assessment(packet,alignment):
    a=copy.deepcopy(alignment);criteria=criteria_availability(packet);existing=a.get('assessment')
    if existing is not None:
        if existing['criteria']!=criteria:raise ValueError('assessment_contract_mismatch')
        return a
    # Legacy imperative outputs may still say no_criteria despite a contract.
    if criteria=='confirmed' and a['verdict']=='no_criteria':
        a['verdict']=None;a['criteria_state']=[];a['criterion_refs']=[]
        a['expected_vs_actual']='已提供验收标准；本批尚未提交对齐判断'
    assessed=a['verdict'] not in (None,'no_criteria')
    a['assessment']=dict(criteria=criteria,state='assessed' if assessed else 'not_assessed',basis='provided_alignment' if assessed else None)
    return a


def assessment_counts(records):
    counts=dict(committed=0,confirmed_assessed=0,confirmed_not_assessed=0,without_confirmed_criteria=0,no_criteria_verdict=0,deterministic_signal=0)
    for r in records:
        if r.get('status')!='committed':continue
        a=r['proposal']['alignment_check'];meta=a.get('assessment')
        if meta is None:meta=normalize_assessment(r['packet'],a)['assessment']
        counts['committed']+=1
        if meta['criteria']=='confirmed':counts['confirmed_'+meta['state']]+=1
        else:counts['without_confirmed_criteria']+=1
        counts['no_criteria_verdict']+=a['verdict']=='no_criteria'
        counts['deterministic_signal']+=meta['basis']=='deterministic_signal'
    return counts
