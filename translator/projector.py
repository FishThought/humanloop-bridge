# coding: utf-8
"""Bounded view-only subtree hoisting; global semantic IDs never change."""
import copy
from distiller.packet import _refs


def project_subtree(snapshot,focus=None,offset=0,limit=9):
    if type(offset) is not int or offset<0 or not 3<=limit<=9:raise ValueError('projection_page_limit')
    tree=snapshot['tree'];nodes=tree['nodes'];by={n['id']:n for n in nodes}
    if focus in ('ROOT','',None):focus=None
    if focus is not None and focus not in by:raise ValueError('focus_not_in_snapshot')
    breadcrumbs=[];cursor=focus;seen=set()
    while cursor:
        if cursor in seen:raise ValueError('cyclic_snapshot_tree')
        seen.add(cursor);n=by[cursor];breadcrumbs.insert(0,dict(node_id=cursor,title=n['title'],kind=n['kind']));cursor=n.get('parent_id')
    breadcrumbs.insert(0,dict(node_id=None,title='全局任务',kind='view_root'))
    root=copy.deepcopy(by[focus]) if focus else dict(id='view:ROOT',kind='view_root',title='全局任务',status='observing',parent_id=None,refs=[],outcome_line=tree.get('now_caption','等待第一批语义整理'),view_only=True)
    root['display_parent_id']=None
    children={}
    for n in nodes:children.setdefault(n.get('parent_id'),[]).append(n)
    # Cluster drill-down is evidence, not a fourth semantic intent level.
    if focus and root['kind']=='cluster':
        refs=list(dict.fromkeys(root.get('refs',[])));items=[]
        for ref in refs:
            items.append(dict(id='view:evidence:'+ref,kind='evidence',title='原始证据 '+ref,outcome_line='目的以行动簇自述为准；本项不是新意图',
                              view_only=True,refs=[ref],parent_id=None,display_parent_id=root['id'],status='observed'))
    else:
        depth=2;items=[]
        def descend(parent,level):
            for child in children.get(parent,[]):
                item=copy.deepcopy(child);item['display_parent_id']=parent or root['id'];items.append(item)
                if level<depth:descend(child['id'],level+1)
        descend(focus,1)
    # Page by direct branches, then keep ancestors of the selected cards.
    chosen={root['id']:root};budget=limit-2
    active=set(tree.get('active_path',[]))
    ordered=items[offset:]
    if offset==0:ordered=sorted(ordered,key=lambda n:(n['id'] not in active,items.index(n)))
    for n in ordered:
        chain=[n];parent=n.get('display_parent_id')
        while parent and parent!=root['id'] and parent not in chosen:
            if parent not in by:break
            p=copy.deepcopy(by[parent]);p['display_parent_id']=p.get('parent_id') or root['id'];chain.insert(0,p);parent=p.get('display_parent_id')
        new=[p for p in chain if p['id'] not in chosen]
        if len(chosen)-1+len(new)<=budget:
            for p in new:chosen[p['id']]=p
    visible=list(chosen.values());omitted=len([n for n in items if n['id'] not in chosen])
    if omitted:
        visible.append(dict(id='view:more',kind='capsule',title='还有 %d 项 · 点击翻页或聚焦'%omitted,outcome_line='折叠仅影响画面，全部历史仍在快照中',status='folded',view_only=True,
                            display_parent_id=root['id'],parent_id=None,refs=[],next_offset=(offset+limit-2)%max(1,len(items))))
    ids=set(chosen);edges=[dict(source=n['display_parent_id'],target=n['id'],relation='contains') for n in visible if n.get('display_parent_id') in ids]
    crossing=[]
    for e in tree.get('transitions',[]):
        src,dst=e['from_id'],e['to_id']
        if src in ids and dst in ids:edges.append(dict(source=src,target=dst,relation='switch',dashed=True,label=e['reason']))
        elif src in ids or dst in ids:crossing.append(dict(e,direction='out' if src in ids else 'in',external_node_id=dst if src in ids else src))
    # Full child navigation is paginated independently from the card budget.
    direct=children.get(focus,[]) if root['kind']!='cluster' else []
    return dict(snapshot_id=snapshot['snapshot_id'],identity=snapshot['identity'],focus_root_id=focus,breadcrumbs=breadcrumbs,
                nodes=visible,edges=edges,crossing_transitions=crossing,total_candidates=len(items),omitted=omitted,offset=offset,
                active_path=tree.get('active_path',[]),direct_children=[dict(node_id=n['id'],title=n['title'],kind=n['kind']) for n in direct[offset:offset+40]],
                next_children_offset=offset+40 if offset+40<len(direct) else None,now_caption=tree.get('now_caption',''),
                alignment_check=snapshot.get('alignment_check'),boundary_markers=snapshot.get('boundary_markers',[]),
                contract=snapshot.get('contract'),view_only_evidence=root['kind']=='cluster')
