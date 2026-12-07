"""Host-owned stability and local annotations; no extra model request fields."""
import copy

AUTHORITY='advisory_only_not_tool_gate'


def settled(node):
    return node.get('stability')=='settled' or (
        node['kind']=='phase' and node.get('status') in ('completed','abandoned') or
        node['kind']=='attempt' and node.get('status') in ('advanced','switched','blocked','abandoned') or
        node['kind']=='cluster' and node.get('status')=='completed')


def normalize_stability(nodes):
    ids={n['id']:n for n in nodes}
    for n in nodes:
        parent=n.get('parent_id');seen=set();frozen=settled(n)
        while parent:
            if parent in seen or parent not in ids:raise ValueError('invalid_tree_ancestry')
            seen.add(parent);p=ids[parent];frozen=frozen or settled(p);parent=p.get('parent_id')
        n['stability']='settled' if frozen else 'tentative'


class ReductionResult(tuple):
    def __new__(cls,tree,memory,proposal,batch_diff,boundary_markers):
        result=super().__new__(cls,(tree,memory,proposal))
        result.batch_diff=batch_diff;result.boundary_markers=boundary_markers
        return result


def boundaries(tree,proposal,batch_diff,transitions=()):
    nodes={n['id']:n for n in tree['nodes']};result=[];seen=set()
    def add(ident,kind,label):
        if ident in nodes and nodes[ident]['kind']=='cluster':ident=nodes[ident].get('parent_id')
        key=(ident,kind)
        if key in seen:return
        seen.add(key);result.append(dict(node_id=ident,boundary_kind=kind,label=label,
                                        advisory_note='建议在此确认（仅观察提示，不拦截工具）',authority=AUTHORITY))
    for change in batch_diff:
        n=nodes.get(change['node_id'])
        if not n:continue
        if n['kind']=='phase' and (change['kind']=='added' or change['kind']=='status_changed' and n.get('status') in ('completed','abandoned')):add(n['id'],'phase_boundary','阶段边界')
        if n['kind']=='attempt' and change['kind'] in ('added','status_changed') and n.get('status') in ('advanced','switched','blocked','abandoned'):add(n['id'],'attempt_boundary','尝试换路边界')
    for edge in transitions:add(edge['from_id'],'attempt_boundary','尝试换路边界')
    path=tree.get('active_path',[]);scope=path[1] if len(path)>1 else path[0] if path else None
    if scope is None:
        scope=next((n['id'] for n in reversed(tree['nodes']) if n['kind']=='attempt'),None)
    a=proposal['alignment_check'];ask=proposal.get('ask_suggestion')
    if a['verdict'] in ('blocked','unverified_claim'):add(scope,'stuck_boundary','卡点边界')
    if any(f['kind']=='boundary_violation' for f in a['findings']) or ask and ask['urgency']=='before_next_action':add(scope,'risk_boundary','高危边界')
    return result


def jitter_metrics(records):
    committed=[r for r in records if r.get('status')=='committed']
    diffs=[d for r in committed for d in r.get('batch_diff',[])]
    return dict(title_revised_count=sum(d['kind']=='title_revised' for d in diffs),
                title_churn_suppressed_count=sum(d['kind']=='title_churn_suppressed' for d in diffs),
                settled_node_count=len({(r.get('arm','observer'),d['node_id']) for r in committed for d in r.get('batch_diff',[]) if d['kind']=='settled'}),
                boundary_marker_count=sum(len(r.get('boundary_markers',[])) for r in committed),
                empty_ops_batches=sum(not r.get('proposal',{}).get('ops',[]) for r in committed))
