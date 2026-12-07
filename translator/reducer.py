"""Validate all operations on a copy; return one atomic state transition."""
import copy
from distiller.packet import _refs
from distiller.signals import wire
from .schema import validate
from .alignment import normalize_assessment
from .stability import ReductionResult,normalize_stability,settled,boundaries


def reduce_tree(tree,memory,packet,proposal):
    p=validate(proposal);i=packet['identity']
    p['alignment_check']=normalize_assessment(packet,p['alignment_check']);p=validate(p)
    if p['base_tree_version']!=tree['version'] or p['request_hash']!=i['request_hash'] or i['base_tree_version']!=tree['version'] or tree['through_seq']!=i['after_seq']:raise ValueError('stale_tree_or_hash')
    allowed=set(packet['tree']['allowed_evidence_refs'])
    if not _refs(p)<=allowed:raise ValueError('proposal_unknown_evidence')
    criteria={c['id'] for k in ('acceptance','boundaries') for c in packet['task'].get(k,[])}
    a=p['alignment_check']
    if not set(a['criterion_refs'])<=criteria or any(c['criterion_id'] not in criteria for c in a['criteria_state']):raise ValueError('unknown_criterion')
    t=copy.deepcopy(tree);m=copy.deepcopy(memory);before={n['id']:copy.deepcopy(n) for n in tree['nodes']}
    normalize_stability(t['nodes']);nodes={n['id']:n for n in t['nodes']};local_changes=[]
    old_transition_count=len(t.get('transitions',[]))
    editable=set(packet['tree']['editable_node_ids']);parents=set(packet['tree']['allowed_new_parent_ids'])
    temps={};created=set();covered=set();keys={wire(b['delta_key']) for b in packet['delta_blocks'] if b['actions'] or b['changes'] or b['decision_cues'] or b['todo_delta']}
    available={wire(b['delta_key']) for b in packet['delta_blocks']}
    next_ids=t.setdefault('next_ids',dict(phase=1,attempt=1,cluster=1))
    def resolve(ident):return temps.get(ident,ident)
    def get(ident,kind=None,write=False):
        ident=resolve(ident)
        if ident not in nodes or (kind is not None and nodes[ident]['kind']!=kind):raise ValueError('unknown_or_wrong_kind_node')
        if write and (settled(nodes[ident]) or nodes[ident].get('archived')):raise ValueError('node_settled_or_archived')
        if write and ident not in editable|created:raise ValueError('node_not_editable')
        return nodes[ident]
    def create(op,kind,parent=None):
        temp=op['temp_id']
        if temp in temps or temp in nodes:raise ValueError('duplicate_temp_id')
        prefix={'phase':'P','attempt':'A','cluster':'C'}[kind]
        ident=prefix+str(next_ids[kind]).zfill(2);next_ids[kind]+=1
        if ident in nodes:raise ValueError('stable_id_collision')
        n=dict(id=ident,kind=kind,parent_id=parent,refs=[],status='active',stability='tentative')
        temps[temp]=ident;nodes[ident]=n;created.add(ident)
        return n
    def parent_ok(ident,kind):
        n=get(ident,kind)
        if settled(n) or n.get('archived'):raise ValueError('parent_settled_or_archived')
        if n['id'] not in parents|created:raise ValueError('new_parent_not_allowed')
        return n['id']
    def freeze_subtree(ident):
        descendants={ident}
        while True:
            more={n['id'] for n in nodes.values() if n.get('parent_id') in descendants}
            if more<=descendants:break
            descendants.update(more)
        for nid in descendants:nodes[nid]['stability']='settled'
    for op in p['ops']:
        kind=op['op'];n=None
        if kind=='upsert_phase':
            if 'temp_id' in op:
                if 'ROOT' not in parents:raise ValueError('root_not_allowed')
                n=create(op,'phase')
            else:n=get(op['phase_id'],'phase',True)
        elif kind=='open_attempt':
            n=create(op,'attempt',parent_ok(op['parent_phase_id'],'phase'))
        elif kind=='update_cluster':
            parent=parent_ok(op['parent_attempt_id'],'attempt')
            n=create(op,'cluster',parent) if 'temp_id' in op else get(op['cluster_id'],'cluster',True)
            if n['parent_id']!=parent:raise ValueError('cluster_reparent_forbidden')
        elif kind=='close_attempt':
            n=get(op['attempt_id'],'attempt',True)
            m.setdefault('prior_attempts',[]).append(dict(id=n['id'],status=op['status'],reason=op['outcome_line'],refs=op['refs']))
            if 'ruled_out_evidence' in op:m.setdefault('ruled_out_attempts',[]).append(dict(id=n['id'],reason=op['ruled_out_evidence']['reason'],refs=op['ruled_out_evidence']['evidence_refs']))
        elif kind=='link_transition':
            src=get(op['from_attempt_id'],'attempt');dst=get(op['to_attempt_id'],'attempt',True)
            if src['id']==dst['id']:raise ValueError('transition_self_loop')
            t.setdefault('transitions',[]).append(dict(from_id=src['id'],to_id=dst['id'],reason=op['reason'],reason_basis=op['reason_basis'],refs=op['refs']))
        elif kind=='annotate_uncertainty':
            if op['target_node_id'] is not None:get(op['target_node_id'])
            t.setdefault('uncertainties',[]).append(dict(target_id=resolve(op['target_node_id']),kind=op['kind'],note=op['note'],refs=op['refs']))
            local_changes.append(dict(node_id=resolve(op['target_node_id']),kind='uncertainty_added'))
        if n is not None:
            suppress=False
            if n['id'] not in created and 'title' in op and op['title']!=n.get('title'):
                upgraded=n.get('intent_basis')!='model_self_report' and op.get('intent_basis')=='model_self_report'
                status_changed='status' in op and op['status']!=n.get('status')
                suppress=not (upgraded or status_changed)
                if suppress:local_changes.append(dict(node_id=n['id'],kind='title_churn_suppressed'))
            for k in ('title','status','outcome_line','intent_basis','outcome_basis','verification'):
                if k in op and not (k=='title' and suppress):n[k]=copy.deepcopy(op[k])
            n['refs']=list(dict.fromkeys(n['refs']+op['refs']))
            if 'verification' in op:
                v=op['verification']
                if v['criterion_id'] not in criteria or not v['evidence_refs'] or op.get('outcome_basis')!='matched_verification':raise ValueError('invalid_verification_claim')
            if kind=='close_attempt' or kind=='upsert_phase' and n.get('status') in ('completed','abandoned') or kind=='update_cluster' and n.get('status')=='completed':freeze_subtree(n['id'])
        for d in op.get('covered_deltas',[]):
            key=wire(d)
            if key not in available:raise ValueError('unknown_delta_revision')
            b=next(b for b in packet['delta_blocks'] if wire(b['delta_key'])==key)
            new_refs=_refs(b)
            if not set(op['refs'])&new_refs:raise ValueError('coverage_requires_delta_evidence')
            if kind=='update_cluster' and op.get('status')=='completed' and b['actions']:
                last=max(b['actions'],key=lambda a:a['seq'])
                if last['diagnostic_observed'] or last['execution']=='pending_result':raise ValueError('completed_cluster_conflicts_with_latest_result')
            covered.add(key)
    if not keys<=covered:raise ValueError('uncovered_delta')
    if not p['ops'] and not p.get('empty_reason'):raise ValueError('empty_ops_requires_reason')
    # Close transitions can refer across methods, never change parent ancestry.
    for n in nodes.values():
        parent=n.get('parent_id');expected={'phase':None,'attempt':'phase','cluster':'attempt'}[n['kind']]
        if expected is None:
            if parent is not None:raise ValueError('phase_has_parent')
        elif parent not in nodes or nodes[parent]['kind']!=expected:raise ValueError('invalid_ancestry')
    t['nodes']=list(nodes.values());t['version']+=1;t['through_seq']=i['through_seq']
    normalize_stability(t['nodes'])
    active=[n for n in t['nodes'] if n['kind']=='cluster' and n['stability']=='tentative' and n.get('status')=='in_progress']
    t['active_path']=[]
    if active:
        c=active[-1];att=nodes[c['parent_id']];t['active_path']=[att['parent_id'],att['id'],c['id']]
    else:
        attempts=[n for n in t['nodes'] if n['kind']=='attempt' and n['stability']=='tentative']
        if attempts:
            att=attempts[-1];t['active_path']=[att['parent_id'],att['id']]
        else:
            phases=[n for n in t['nodes'] if n['kind']=='phase' and n['stability']=='tentative']
            if phases:t['active_path']=[phases[-1]['id']]
    t['now_caption']=p['now_caption']
    diff=[]
    for n in t['nodes']:
        old=before.get(n['id'])
        if old is None:diff.append(dict(node_id=n['id'],kind='added'))
        else:
            if old.get('title')!=n.get('title'):diff.append(dict(node_id=n['id'],kind='title_revised'))
            if old.get('status')!=n.get('status'):diff.append(dict(node_id=n['id'],kind='status_changed',prev_status=old.get('status'),next_status=n.get('status')))
        if n['stability']=='settled' and (old is None or not settled(old)):diff.append(dict(node_id=n['id'],kind='settled'))
    diff+=local_changes
    return ReductionResult(t,m,p,diff,boundaries(t,p,diff,t.get('transitions',[])[old_transition_count:]))
