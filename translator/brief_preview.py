# coding: utf-8
"""Six-section context-only handoff; never controls files or creates a session."""
from .verification import assess


def compile_brief(anchor,snapshot,facts,new_guidance='',postscript=None,max_characters=16000,finalize=True,
                  checkpoint_binding=None,bridge_store=None):
    if anchor['snapshot_id']!=snapshot['snapshot_id']:raise ValueError('brief_anchor_snapshot_mismatch')
    if anchor['scope_id']!=snapshot['scope_id'] or anchor['snapshot_seq']!=snapshot['identity']['semantic_seq']:raise ValueError('brief_anchor_scope_or_cut_mismatch')
    if facts.get('snapshot_id')!=snapshot['snapshot_id'] or facts.get('through_seq')!=anchor['snapshot_seq']:raise ValueError('brief_fact_snapshot_mismatch')
    from distiller.packet import _refs
    import re
    for ref in _refs(dict(snapshot=snapshot,facts=facts)):
        match=re.fullmatch(r'E(\d+):\d+',ref)
        if match and int(match[1])>anchor['snapshot_seq']:raise ValueError('brief_future_evidence')
    if not isinstance(new_guidance,str) or len(new_guidance)>2000:raise ValueError('guidance_limit')
    from .continuation_contract import resolve_restore
    restoration=resolve_restore(anchor,checkpoint_binding,bridge_store)
    verification=assess(snapshot,facts);task=snapshot.get('task',{})
    refs=set(anchor.get('evidence_refs',[]))
    sections=[dict(title='目标与契约',content=dict(goal=task.get('effective_goal') or task.get('original_goal'),contract=snapshot.get('contract'),acceptance=task.get('acceptance',[]),boundaries=task.get('boundaries',[]))),
              dict(title='已实证推进',content=dict(goal_verification=verification,execution_observations_not_goal_acceptance=facts['verification_observations'])),
              dict(title='锚点前已证实死路',content=snapshot.get('memory',{}).get('ruled_out_attempts',[])),
              dict(title='未验改动与未解报错',content=dict(artifacts=facts['artifacts'],issues=facts['unresolved_issues'],pending=facts['pending_calls'])),
              dict(title='用户新指导',content=new_guidance if new_guidance.strip() else '未提供；不自动生成指导'),
              dict(title='工作区状态',content=dict({k:v for k,v in restoration.items() if k!='source_anchor_id'},semantic_seq=anchor['snapshot_seq'],completeness=facts['completeness'],
                   startup_contract='preview_only_no_session_no_workspace_write; explicit draft creation, host binding and start are separate'))]
    from distiller.packet import _refs
    from distiller.signals import wire
    refs.update(_refs(sections));text='\n\n'.join('## %d. %s\n%s'%(i+1,s['title'],wire(s['content'])) for i,s in enumerate(sections))
    result=dict(anchor=anchor,source_snapshot_id=snapshot['snapshot_id'],cutoff_seq=anchor['snapshot_seq'],sections=sections,
                evidence_refs=sorted(refs),context_only=True,extra_model_calls=0,preview=text,postscript=None,
                budget=dict(max_characters=max_characters,characters=len(text),status='ready' if len(text)<=max_characters else 'over_budget_not_silently_truncated'))
    by={n['id']:n for n in snapshot['tree']['nodes']}
    active=next((by[k] for k in reversed(snapshot['tree'].get('active_path',[])) if k in by),None)
    selected={anchor['node_id']}
    if anchor['node_id'] not in by:raise ValueError('brief_anchor_node_missing')
    # Descendants only: transitions to a later attempt are not anchor children.
    for _ in range(len(by)):
        children={k for k,n in by.items() if n.get('parent_id') in selected}
        if children<=selected:break
        selected.update(children)
    result['priority_context']=dict(anchor_node_id=anchor['node_id'],
        anchor_refs=sorted(_refs([by[k] for k in sorted(selected)])),
        active_node_id=active['id'] if active else None,active_refs=list(active.get('refs',[])) if active else [])
    if postscript is not None:
        if postscript['identity']['semantic_seq']<=anchor['snapshot_seq'] or postscript['scope_id']!=anchor['scope_id']:raise ValueError('postscript_scope_or_time_mismatch')
        old={x['id'] for x in sections[2]['content']};later=[x for x in postscript.get('memory',{}).get('ruled_out_attempts',[]) if x['id'] not in old]
        result['postscript']=dict(title='事后附加排坑：不属于锚点当时事实',source_snapshot_id=postscript['snapshot_id'],source_seq=postscript['identity']['semantic_seq'],items=later)
    result['restoration']=restoration
    from .brief_budget import budget_brief
    return budget_brief(result) if finalize else result
