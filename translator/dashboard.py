# coding: utf-8
"""Endsley-style local projection, not a second semantic model."""
from .verification import assess
from .readability import inspect_tree


def project_dashboard(snapshot,facts):
    tree=snapshot['tree'];by={n['id']:n for n in tree['nodes']};active=next((by[i] for i in reversed(tree.get('active_path',[])) if i in by),None)
    todo=facts.get('native_todos') or {};items=todo.get('items')
    plans=[x for x in items if isinstance(x,dict) and x.get('status') in ('in_progress','pending','not_started')] if isinstance(items,list) else []
    plans=sorted(plans,key=lambda x:x.get('status')!='in_progress')
    criteria=assess(snapshot,facts);warnings=inspect_tree(tree)
    return dict(snapshot_id=snapshot['snapshot_id'],current_direction=active['title'] if active else tree.get('now_caption',''),
        current_outcome=active.get('outcome_line') if active else None,next_native_plan=plans[0] if plans else None,
        acceptance=criteria,artifacts=facts['artifacts'],unresolved_issues=facts['unresolved_issues'],
        ruled_out_attempts=snapshot.get('memory',{}).get('ruled_out_attempts',[]),
        pending_calls=facts['pending_calls'],completeness=facts['completeness'],readability_findings=warnings,
        evidence_legend=dict(verified='明确匹配验收且版本有效',native='观察到工具结果，不代表整体验收',unverified='自述/证据不足/版本未知'),
        authority='read_only_projection_no_tool_gate')


def folded_changes(old,new,visible_ids,diff):
    if old['scope_id']!=new['scope_id']:raise ValueError('badge_scope_mismatch')
    by={n['id']:n for n in new['tree']['nodes']};before={n['id']:n for n in old['tree']['nodes']};visible=set(visible_ids);groups={};external=[]
    for change in diff['changes']:
        ident=change['node_id'];cursor=ident;seen=set()
        while cursor not in visible and cursor not in seen:
            seen.add(cursor);node=by.get(cursor) or before.get(cursor)
            cursor=node.get('parent_id') if node else None
            if cursor is None:break
        if cursor in visible:groups.setdefault(cursor,set()).add(ident)
        else:external.append(ident)
    return dict(from_snapshot_id=old['snapshot_id'],to_snapshot_id=new['snapshot_id'],
                badges=[dict(node_id=k,changed_node_count=len(v),label='有新进展',changed_node_ids=sorted(v)) for k,v in groups.items()],
                external_node_ids=sorted(set(external)),completion_not_inferred=True)
