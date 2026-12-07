# coding: utf-8
"""Snapshot-only narrative projection. No inference, model calls or tree edits."""
import re
from distiller.packet import _refs
from .verification import assess

SCHEMA='humanloop.storyline/v1'
EXECUTION=dict(active='进行中',in_progress='进行中',completed='执行结束（非验收）',
               advanced='已有推进（非验收）',switched='已换路',abandoned='已放弃',
               blocked='受阻',partial='部分推进',paused='已暂停')


def drill_counts(tree):
    children={}
    for node in tree['nodes']:children.setdefault(node.get('parent_id'),[]).append(node)
    result={}
    for n in tree['nodes']:
        refs=list(dict.fromkeys(n.get('refs',[])))
        result[n['id']]=dict(child_count=len(children.get(n['id'],[])),
            expandable_count=len(refs) if n['kind']=='cluster' else len(children.get(n['id'],[])),
            expansion_unit='证据条目' if n['kind']=='cluster' else '子节点')
    result['view:ROOT']=dict(child_count=len(children.get(None,[])),
                           expandable_count=len(children.get(None,[])),expansion_unit='阶段')
    return result


def compile_storyline(snapshot,facts):
    sid=snapshot['snapshot_id'];cut=snapshot['identity']['semantic_seq'];tree=snapshot['tree']
    if facts.get('snapshot_id')!=sid or facts.get('through_seq')!=cut:
        raise ValueError('storyline_fact_snapshot_mismatch')
    if tree['through_seq']!=cut:raise ValueError('storyline_tree_cut_mismatch')
    for ref in _refs(dict(tree=tree,task=snapshot.get('task',{}),facts=facts)):
        m=re.fullmatch(r'E(\d+):\d+',ref)
        if m and int(m[1])>cut:raise ValueError('storyline_future_evidence')
    for key in ('artifacts','unresolved_issues','tool_outcomes','verification_observations','pending_calls'):
        if any(type(x.get('seq')) is int and x['seq']>cut for x in facts.get(key,[])):
            raise ValueError('storyline_future_fact')
    nodes=tree['nodes'];by={n['id']:n for n in nodes};order={n['id']:i for i,n in enumerate(nodes)}
    children={}
    for n in nodes:children.setdefault(n.get('parent_id'),[]).append(n)
    def subtree(n):
        found=[];queue=list(children.get(n['id'],[]));seen={n['id']}
        while queue:
            child=queue.pop(0)
            if child['id'] in seen:raise ValueError('storyline_cyclic_tree')
            seen.add(child['id']);found.append(child);queue.extend(children.get(child['id'],[]))
        return found
    def seq(n):
        refs=[ref for item in [n]+subtree(n) for ref in item.get('refs',[])]
        values=[int(m[1]) for ref in refs for m in [re.fullmatch(r'E(\d+):\d+',ref)] if m]
        return min(values) if values else None
    verification=assess(snapshot,facts)
    node_verified=set()
    for n in nodes:
        if n.get('outcome_basis')=='matched_verification':
            single=dict(snapshot,tree=dict(tree,nodes=[n]))
            if assess(single,facts)['verified']:node_verified.add(n['id'])
    def evidence(n):
        basis=n.get('outcome_basis','unknown')
        if basis=='matched_verification':
            v=n.get('verification') or {}
            return '已匹配实证验收' if n['id'] in node_verified else '验证主张尚未获实证核验'
        return dict(native_tool_result='有工具返回（非验收）',native_diff='有原生改动（未验）',
                    model_self_report='仅模型自述',unknown='依据未记录').get(basis,'依据未记录')
    phases=[n for n in nodes if n['kind']=='phase']
    goal=snapshot.get('task',{}).get('effective_goal')
    goal=goal.get('text') if isinstance(goal,dict) else goal
    goal=goal.strip() if isinstance(goal,str) else ''
    goal_origin='snapshot_effective_goal' if goal else 'first_phase' if phases else 'unrecorded'
    goal=goal or (phases[0]['title'] if phases else '目标未记录')
    routes=[]
    for n in nodes:
        if n['kind'] not in ('phase','attempt'):continue
        descendants=subtree(n);clusters=[x for x in descendants if x['kind']=='cluster']
        routes.append(dict(node_id=n['id'],parent_id=n.get('parent_id'),kind=n['kind'],title=n['title'],
            status=n['status'],execution_label=EXECUTION.get(n['status'],'状态未记录'),
            evidence_label=evidence(n),outcome_basis=n.get('outcome_basis','unknown'),
            outcome_line=n.get('outcome_line') or '结果未记录',step_count=len(clusters),step_unit='行动簇',
            earliest_evidence_seq=seq(n),time_basis='earliest_retained_subtree_evidence_not_creation_time' if seq(n) is not None else 'tree_order_only',
            switch_reasons=[dict(from_id=e['from_id'],from_title=by[e['from_id']]['title'],reason=e['reason'],
                                 reason_basis=e.get('reason_basis','unknown'),evidence_refs=list(e.get('refs',[])))
                for e in tree.get('transitions',[]) if e['to_id']==n['id'] and e['from_id'] in by]))
    routes.sort(key=lambda n:(n['earliest_evidence_seq'] is None,n['earliest_evidence_seq'] or 0,n['kind']!='phase',order[n['node_id']]))
    for i,n in enumerate(routes):n['ordinal']=i+1
    active=next((by[x] for x in reversed(tree.get('active_path',[])) if x in by),None)
    active_refs=set(active.get('refs',[])) if active else set()
    issues=facts.get('unresolved_issues',[])
    related=[x for x in issues if active_refs&set(x.get('source_refs',[]))]
    recent=sorted(related or issues,key=lambda x:x.get('seq',-1),reverse=True)
    claims=[dict(node_id=n['id'],title=n['title'],outcome_line=n.get('outcome_line') or '结果未记录',
                 evidence_label=evidence(n),evidence_refs=list(n.get('refs',[])))
            for n in nodes if n.get('outcome_basis','unknown') in ('model_self_report','unknown') or
            n.get('outcome_basis')=='matched_verification' and n['id'] not in node_verified]
    active_claim=next((x for x in claims if active and x['node_id']==active['id']),None)
    return dict(schema_version=SCHEMA,display_snapshot_id=sid,through_seq=cut,tree_version=tree['version'],
        goal=dict(text=goal,origin=goal_origin),routes=routes,drill_counts=drill_counts(tree),
        blockers=dict(active_node_id=active['id'] if active else None,active_title=active['title'] if active else '活跃意图未记录',
            active_outcome=active.get('outcome_line') if active else None,unresolved_count=len(issues),related_count=len(related),
            recent=[dict(seq=x.get('seq'),diagnostic=x.get('diagnostic',''),http=list(x.get('http',[])),source_refs=list(x.get('source_refs',[]))) for x in recent[:3]],
            omitted_count=max(0,len(recent)-3),recent_scope='active_evidence' if related else 'whole_snapshot_context',
            label='当前快照无未解报错记录' if not issues else '未解观察不等于当前任务判失败'),
        verification=verification,unverified_claims=claims,active_unverified_claim=active_claim,
        unverified_change_count=len(facts.get('artifacts',[])),extra_model_calls=0,
        disclaimer='执行结束、定稿、HTTP 200或模型自述均不等于已通过验收',
        order_basis='earliest_retained_evidence_then_snapshot_tree_order; not wall-clock creation timestamps')
