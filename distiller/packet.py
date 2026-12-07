# -*- coding: utf-8 -*-
"""Bounded, HMAC-redacted operator script packets. Full evidence stays local."""
import copy
from .signals import wire, digest, decision_excerpt, DIAGNOSTIC
from .core import VERSION
from .compression import project
from .privacy import redact_export


def _refs(value):
    out=set()
    if isinstance(value,dict):
        for key,child in value.items():
            if key in ('source_refs','call_context_refs','refs','evidence_refs') and isinstance(child,list):out.update(r for r in child if isinstance(r,str))
            else:out.update(_refs(child))
    elif isinstance(value,list):
        for item in value:out.update(_refs(item))
    return out


def short(text,limit=240):
    text=text if isinstance(text,str) else wire(text)
    return text if len(text)<=limit else text[:limit*2//3]+' [省略] '+text[-limit//3:]


def safe_short(engine,text,limit=240):
    return short(redact_export(engine.redactor,text),limit)


def todo_view(value):
    if not value:return None
    items=value.get('items',[])
    if not isinstance(items,list):return dict(seq=value['seq'],items=None,source_refs=value['source_refs'],partial=True)
    ranked=sorted(enumerate(items),key=lambda pair:(pair[1].get('status')!='in_progress' if isinstance(pair[1],dict) else True,pair[0]))
    selected=[]
    for index,item in ranked[:4]:
        if isinstance(item,dict):selected.append(dict(id=item.get('id'),native_index=index,content=short(item.get('content',item.get('text','')),120),status=item.get('status','unknown')))
    return dict(seq=value['seq'],items=selected,source_refs=value['source_refs'],omitted_items=max(0,len(items)-len(selected)))


def group_delta(engine,g,after):
    rows=[a for a in g['operations'] if a['seq']>after];by_id={}
    for row in rows:by_id.setdefault(row['action_id'],[]).append(row)
    actions=[];results=[]
    variants={}
    for row in g['operations']:
        fingerprint=row['analysis']['operation_fingerprint']
        if fingerprint not in variants:variants[fingerprint]='v%d'%(len(variants)+1)
    for ident,items in by_id.items():
        last=items[-1];a=last['analysis'];rr=[r for r in items if r['record_kind']=='result'];r=rr[-1] if rr else None
        refs=list(dict.fromkeys(x for item in items for x in item['source_refs']))
        context=list(dict.fromkeys(x for item in items for x in item.get('call_context_refs',[]) if x not in refs))
        action=dict(action_id=ident,seq=last['seq'],tool=a['tool'],role=a.get('compression_role',a['family']),
                    targets=a.get('literal_paths',[]) or a.get('route_families',[]),embedded_role=a.get('embedded_role'),
                    source_refs=refs,call_context_refs=context,execution=r['execution'] if r else 'pending_result',
                    http=[code for o in (r['observations'] if r else []) if o['kind']=='http_status' for code in o['trajectory']],
                    diagnostic_observed=bool(r and (r['observed_issue'] or r['http_non_2xx_observed'])),parameter_variant=variants[a['operation_fingerprint']])
        if not action['targets']:action['command_excerpt']=safe_short(engine,engine.model_command_sources.get(ident,a.get('command_excerpt') or ''),140)
        actions.append(action)
        if r:results.append(r)
    errors=[r for r in results if r['observed_issue'] or r['http_non_2xx_observed']]
    chosen={r['seq']:r for r in errors[:1]+results[-1:]}
    excerpts=[]
    for r in chosen.values():
        diagnostic='\n'.join(d['text'] for o in r['observations'] if o['kind']=='diagnostics' for d in o['items'])
        full=engine.model_text_sources.get(r['source_refs'][0],r['output']['text'])
        excerpts.append(dict(seq=r['seq'],text=safe_short(engine,diagnostic or full,320),source_refs=r['source_refs'],partial=True))
    changes={}
    for c in g['changes']:
        if c['seq']>after:changes.setdefault(c['path'],[]).append(c)
    change_views=[]
    for path,cs in changes.items():
        distinct=list({c['native']['source_sha256']:c for c in cs}.values())
        kept=list({c['seq']:c for c in distinct[:1]+distinct[-1:]}.values())
        change_views.append(dict(seq=cs[-1]['seq'],path=path,edit_count=len(cs),
                                 native_hunks=[dict(text=safe_short(engine,engine.model_text_sources.get(c['source_refs'][0],c['native']['text']),240),source_refs=c['source_refs']) for c in kept],
                                 omitted_distinct_hunks=max(0,len(distinct)-len(kept)),
                                 basis='observed_diff_fragments_not_assumed_whole_file_snapshots',
                                 source_refs=[r for c in cs for r in c['source_refs']]))
    cues=[c for c in g['decision_cues'] if c['seq']>after]
    chosen_cues=list({(c['seq'],c['basis']):c for c in cues[:1]+cues[-1:]}.values())
    cue_views=[]
    for c in chosen_cues:
        full=engine.model_text_sources.get(c['source_refs'][0],''.join(s['text'] for s in c['spans']))
        safe=redact_export(engine.redactor,full)
        sample=decision_excerpt(safe,200)
        cue_views.append(dict(seq=c['seq'],basis=c['basis'],spans=sample['spans'],coordinate_space='redacted_source',source_refs=c['source_refs'],omitted_characters=sample['omitted_characters']))
    return dict(id=g['id'],revision=g['revision'],state=g['state'],kind=g['kind'],title=safe_short(engine,g['title'],160),seq_range=g['seq_range'],
                owned_event_ids=[i for i in g['owned_event_ids'] if engine.evidence[i]['seq']>after],
                call_count=sum(a['record_kind']=='call' for a in rows),variant_count=g['variant_count'],actions=actions,
                result_excerpts=excerpts,changes=change_views,decision_cues=cue_views,omitted_decision_cues=max(0,len(cues)-len(chosen_cues)),
                todo_delta=[dict(seq=x['seq'],after=todo_view(x['after']),source_refs=x['after']['source_refs']) for x in g['todo_delta'] if x['seq']>after],
                goal_verification='unknown',grouping_basis='operator_compression_not_semantic_intent')


def build_input(engine,after_seq=None,tree=None,max_bytes=12288,memory_limit=3,defer_finalization=False):
    if type(max_bytes) is not int or max_bytes<1024 or type(memory_limit) is not int or memory_limit<1:raise ValueError('invalid packet limits')
    first=engine.first_seq if engine.first_seq is not None else engine.context.get('first_seq',0)
    end=engine.cursor if engine.cursor is not None else first-1
    after=max(first-1,end-40) if after_seq is None else after_seq
    if type(after) is not int or not first-1<=after<=end:raise ValueError('after_seq is outside this visible prefix')
    groups=project(engine)
    delta=[group_delta(engine,g,after) for g in groups if g['seq_range'][1]>after]
    delta=[g for g in delta if g['owned_event_ids']]
    carry=[]
    for g in [g for g in groups if g['seq_range'][1]<=after][-2:]:
        carry.append(dict(id=g['id'],kind=g['kind'],title=safe_short(engine,g['title'],100),failure_count=g['failure_count'],
                          source_refs=[r for a in g['operations'][-1:] for r in a['source_refs']]))
    for g in groups:
        old=[a for a in g['operations'] if a['seq']<=after][-1:]
        if old and g['seq_range'][0]<=after<g['seq_range'][1]:carry.append(dict(id=g['id'],title='同一开放块的前情',source_refs=old[0]['source_refs']))
    issues=sorted([i for i in engine.issues.values() if i['state']=='unresolved'],key=lambda i:-i['observations'][-1]['seq'])
    issue_views=[]
    for i in issues[:memory_limit]:
        obs=i['observations'][-1]
        raw=engine.model_text_sources.get(i['source_refs'][-1],'\n'.join(d['text'] for d in obs.get('diagnostic_examples',[])))
        diagnostic='\n'.join(line for line in raw.splitlines() if DIAGNOSTIC.search(line)) or raw
        issue_views.append(dict(id=i['id'],state=i['state'],target=i['target'],occurrences=len(i['observations']),
                               diagnostic=safe_short(engine,diagnostic,180),
                               http=obs.get('http_trajectory',[]),exits=obs['execution']['exit_codes'],source_refs=list(dict.fromkeys(i['source_refs'][:1]+i['source_refs'][-1:]))))
    changes=list(engine.unverified_changes.values())[-2:]
    tasks=engine.tasks
    def task_text(t,limit):
        full=engine.model_task_sources.get(t['seq'],t['text']['text'])
        return safe_short(engine,full,limit)
    task=dict(version=len(tasks),objective=dict(text=task_text(tasks[0],360)) if tasks else None,
              constraints=None,acceptance=None,source_refs=tasks[0]['source_refs'] if tasks else [],
              latest_guidance=dict(text=dict(text=task_text(tasks[-1],240)),source_refs=tasks[-1]['source_refs']) if len(tasks)>1 else None,
              original_message_partial=bool(tasks and tasks[0]['text']['source_characters']>360),guidance_history_incomplete=len(tasks)>2)
    if tree is None:tree_value=dict(binding='unbound_preflight_no_semantic_model_has_run',version=None,nodes=[],active_path=[],editable_node_ids=[])
    else:
        if not isinstance(tree,dict) or type(tree.get('version')) is not int or tree['version']<0 or tree.get('dataset_id')!=engine.dataset_id or type(tree.get('through_seq')) is not int or tree['through_seq']>after:raise ValueError('tree must bind this dataset and prior prefix')
        tree_value=copy.deepcopy(tree)
    pending=[a for a in engine.actions.values() if a['state']=='pending']
    packet=dict(schema_version='humanloop.translator-input/v2',
                identity=dict(dataset_id=engine.dataset_id,session_id=engine.session_id,run_id=None,route_id=None,epoch=engine.context_epoch,batch_id='%s:%s'%(after,end),after_seq=after,through_seq=end,base_tree_version=tree_value['version'],analyzer_version=VERSION,request_hash=None),
                task=task,scope=dict(route_id=None,context_epoch=engine.context_epoch,prior_state_unknown=engine.context.get('prior_state_unknown',engine.first_seq!=0),source_gaps=copy.deepcopy(engine.gaps)),
                delta_blocks=delta,carry=dict(context_only_blocks=carry,pending_calls=[dict(id=a['id'],call_id=a['call_id'],call_seq=a['call_seq'],source_refs=a['call_refs']) for a in pending[:4]],pending_omitted=max(0,len(pending)-4),evidence_catalog=[]),
                tree=tree_value,memory=dict(unresolved_issues=issue_views,unverified_changes=[dict(path=c['path'],seq=c['seq'],source_refs=c['source_refs'],state='unverified') for c in changes],ruled_out_attempts=[],checkpoint_refs=[],memory_incomplete=len(issues)>memory_limit or len(engine.unverified_changes)>2,omitted_issue_count=max(0,len(issues)-memory_limit),omitted_change_count=max(0,len(engine.unverified_changes)-2)),
                controls=dict(native_todos=todo_view(engine.todos),pause_requested=None,execution_authority='none'),
                limits=dict(locale='zh-CN',max_input_bytes=max_bytes,max_input_tokens=None,max_output_tokens=1024,allowed_operations=['upsert_phase','open_attempt','update_cluster','close_attempt','link_transition','annotate_uncertainty'],alignment_check_required_fields=['verdict','expected_vs_actual','evidence_refs','suggested_action'],alignment_authority='advisory_only_not_tool_gate'))
    refs=_refs(packet);catalog={f['ref']:f for e in engine.evidence.values() for f in e['fields']}
    if not refs<=set(catalog):raise ValueError('dangling evidence reference')
    packet['carry']['evidence_catalog']=[dict(ref=r,observed_seq=catalog[r]['observed_seq']) for r in sorted(refs)]
    packet['tree']['allowed_evidence_refs']=sorted(refs)
    if defer_finalization:
        return packet,None
    packet=redact_export(engine.redactor,packet)
    packet['privacy']=dict(mode='experiment_scoped_hmac',coverage='known_values_and_labeled_patterns_not_guaranteed_complete')
    def background_size():
        bg=dict(packet);bg['delta_blocks']=[]
        return len(wire(bg).encode('utf-8'))+64
    while background_size()>6144 and len(packet['memory']['unresolved_issues'])>1:
        packet['memory']['unresolved_issues'].pop()
        packet['memory']['omitted_issue_count']+=1;packet['memory']['memory_incomplete']=True
        live=_refs(packet)
        packet['carry']['evidence_catalog']=[r for r in packet['carry']['evidence_catalog'] if r['ref'] in live]
        packet['tree']['allowed_evidence_refs']=sorted(live)
    while background_size()>6144 and len(packet['carry']['context_only_blocks'])>1:
        packet['carry']['context_only_blocks'].pop(0)
        packet['carry']['omitted_context_blocks']=packet['carry'].get('omitted_context_blocks',0)+1
        live=_refs(packet)
        packet['carry']['evidence_catalog']=[r for r in packet['carry']['evidence_catalog'] if r['ref'] in live]
        packet['tree']['allowed_evidence_refs']=sorted(live)
    body=copy.deepcopy(packet);del body['identity']['request_hash'];packet['identity']['request_hash']=digest(body)
    size=len(wire(packet).encode('utf-8'));bg=copy.deepcopy(packet);bg['delta_blocks']=[];background=len(wire(bg).encode('utf-8'))
    budget=dict(status='packet_too_large' if size>max_bytes else 'ready_preflight',input_bytes=size,background_bytes=background,background_limit_bytes=6144,background_within_limit=background<=6144,max_input_bytes=max_bytes,tokens=None,actual_api_calls=0,model_ready=False,reason='read-only preflight; semantic translator not dispatched',required_action='split contiguous prefix; never discard source ownership' if size>max_bytes else None)
    return packet,budget
