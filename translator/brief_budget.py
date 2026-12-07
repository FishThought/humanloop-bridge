"""Deterministic bounded handoff body with content-addressed overflow records."""
import copy
import re
from distiller.signals import digest,wire
from distiller.packet import _refs

REVISION='humanloop.continuation-brief/v2'
LEGACY_REVISION='humanloop.continuation-brief/v1'
MAX_OVERFLOW_FILE_BYTES=4*1024*1024
MAX_OVERFLOW_TOTAL_BYTES=32*1024*1024


def _shape(result):
    if not isinstance(result,dict):raise ValueError('brief_object_required')
    if not isinstance(result.get('anchor'),dict):raise ValueError('brief_anchor_object_required')
    if not isinstance(result['anchor'].get('anchor_id'),str):raise ValueError('brief_anchor_id_required')
    if not isinstance(result.get('restoration'),dict):raise ValueError('brief_restoration_object_required')


def overflow_bytes(result):
    """Validate before creating any branch files; limits measure serialized UTF-8."""
    if not isinstance(result,dict):raise ValueError('brief_object_required')
    rows=result.get('overflow_records',{});index=result.get('overflow_index',{})
    if not isinstance(rows,dict) or not isinstance(index,dict):raise ValueError('brief_overflow_object_required')
    if set(rows)!=set(index):raise ValueError('brief_overflow_index_mismatch')
    total=0;encoded={}
    for handle,items in rows.items():
        if not isinstance(handle,str) or re.fullmatch(r'idx_[0-9a-f]{64}',handle) is None:raise ValueError('brief_overflow_handle_invalid')
        meta=index[handle]
        if not isinstance(items,list) or not isinstance(meta,dict):raise ValueError('brief_overflow_integrity_error')
        try:data=wire(items).encode('utf-8')
        except (TypeError,ValueError,UnicodeError):raise ValueError('brief_overflow_invalid_json') from None
        if len(data)>MAX_OVERFLOW_FILE_BYTES:raise ValueError('brief_overflow_file_limit')
        total+=len(data)
        if total>MAX_OVERFLOW_TOTAL_BYTES:raise ValueError('brief_overflow_total_limit')
        actual=digest(items)
        if actual!=meta.get('records_sha256') or handle!='idx_'+actual:raise ValueError('brief_overflow_integrity_error')
        encoded[handle]=data
    return encoded


def _payload(result):
    return {k:v for k,v in result.items() if k not in ('brief_digest','binding_digest','overflow_records')}


def content_digest(result):
    _shape(result)
    body=copy.deepcopy(_payload(result))
    # Only bookmark-instance IDs vary. Snapshot/run/generation/node/contract,
    # evidence, privacy identity and restoration provenance remain significant.
    body['anchor'].pop('anchor_id',None)
    body.get('restoration',{}).pop('source_anchor_id',None)
    return digest(body)


def binding_digest(result):
    _shape(result)
    return digest(dict(payload=_payload(result),brief_digest=result['brief_digest']))


def budget_brief(result):
    """Call only after export redaction. Digest binds the exact displayed body."""
    result=copy.deepcopy(result);sections=result['sections'];limit=result['budget']['max_characters']
    def render():return '\n\n'.join('## %d. %s\n%s'%(i+1,s['title'],wire(s['content'])) for i,s in enumerate(sections))
    def count():return len(render())+(len(wire(result['postscript'])) if result.get('postscript') is not None else 0)
    if type(limit) is not int or limit<1:raise ValueError('invalid_brief_budget')
    overflow={};index={};compacted=False
    # Sections 1/5/6 and the explicitly selected postscript are never truncated.
    candidates=[(sections[1]['content'],'execution_observations_not_goal_acceptance'),
                (sections[2],'content')]+[(sections[3]['content'],k) for k in ('artifacts','issues','pending')]
    selection=[]
    active_refs=set(result.get('priority_context',{}).get('active_refs',[]))
    anchor_refs=set(result.get('priority_context',{}).get('anchor_refs',[]))
    if count()>limit:
        for parent,key in candidates:
            items=parent[key]
            if not isinstance(items,list) or not items:continue
            groups={}
            for item in items:
                if key=='artifacts':signature=wire(dict(path=str(item.get('path','')).replace('\\','/').casefold()))
                elif key=='issues':signature=wire(dict(diagnostic=re.sub(r'\s+',' ',item.get('diagnostic','')).strip(),http=item.get('http'),target=item.get('target')))
                else:signature=wire(item)
                groups.setdefault(signature,[]).append(item)
            handle='idx_'+digest(items)
            overflow[handle]=copy.deepcopy(items)
            index[handle]=dict(record_count=len(items),group_count=len(groups),evidence_refs=sorted(_refs(items)),records_sha256=digest(items))
            bucket=dict(grouped=[],omitted_count=len(items),index_handle=handle,records_sha256=digest(items))
            parent[key]=bucket;compacted=True
            for group in groups.values():
                refs=sorted(_refs(group),key=lambda r:(int(re.match(r'E(\d+)',r)[1]) if re.match(r'E(\d+)',r) else 2**62,r))
                recent=max((int(re.match(r'E(\d+)',r)[1]) for r in refs if re.match(r'E(\d+)',r)),default=-1)
                sample=max(enumerate(group),key=lambda pair:(pair[1].get('seq',-1),pair[0]))[1]
                summary=dict(example=sample,record_count=len(group),occurrences=sum(x.get('occurrences',1) for x in group),
                             first_evidence_ref=refs[0] if refs else None,last_evidence_ref=refs[-1] if refs else None)
                anchor_related=bool(anchor_refs&set(refs));relevant=bool(active_refs&set(refs))
                rank=0 if key=='issues' and anchor_related else 1 if key=='issues' and relevant else 2 if key=='artifacts' else 3 if key=='content' else 4
                selection.append((rank,-recent,len(selection),bucket,summary))
        # Keep the most useful groups until 90% of the hard budget. Mandatory
        # sections may already exceed that watermark; never truncate them.
        baseline=count();watermark=max(baseline,int(limit*.9))
        kept=0
        for _,_,_,bucket,summary in sorted(selection,key=lambda x:x[:3]):
            bucket['grouped'].append(summary);bucket['omitted_count']-=summary['record_count']
            if count()>min(limit,watermark):
                bucket['grouped'].pop();bucket['omitted_count']+=summary['record_count']
            else:kept+=1
        result['selection_policy']=dict(name='anchor_issues_then_active_issues_then_artifacts_then_recent_ruled_out_then_history',
            watermark_fraction=.9,kept_groups=kept,total_groups=len(selection),
            priority_source='same_snapshot_anchor_subtree_then_active_refs_not_latest_runtime')
    result['preview']=render()
    size=count();result['schema_version']=REVISION;result['budget_revision']='deterministic-topk-overflow/v3'
    result['overflow_records']=overflow;result['overflow_index']=index
    overflow_bytes(result)
    result['budget'].update(characters=size,status='mandatory_content_exceeds_budget' if size>limit else 'compacted_with_index' if compacted else 'ready',
        measurement='exported_preview_plus_explicit_postscript_unicode_characters',start_allowed=size<=limit)
    # Long ref inventories live in the private overflow index, not the model body.
    result['evidence_ref_count']=len(result.get('evidence_refs',[]))
    result['prompt_body']=dict(preview=result['preview'],postscript=result.get('postscript'))
    result['digest_contract']='v2_content_excludes_only_bookmark_instance_ids; binding_preserves_exact_anchor'
    result['brief_digest']=content_digest(result)
    result['binding_digest']=binding_digest(result)
    return result


def validate_brief(result,expected_digest,expected_binding_digest=None):
    _shape(result)
    revision=result.get('schema_version')
    if revision not in (REVISION,LEGACY_REVISION):raise ValueError('brief_schema_mismatch')
    actual=content_digest(result) if revision==REVISION else digest({k:v for k,v in result.items() if k not in ('brief_digest','overflow_records')})
    if actual!=expected_digest or result.get('brief_digest')!=actual:raise ValueError('brief_digest_mismatch')
    if revision==REVISION:
        if result.get('restoration',{}).get('source_anchor_id')!=result['anchor']['anchor_id']:raise ValueError('brief_anchor_binding_mismatch')
        bound=binding_digest(result)
        if bound!=result.get('binding_digest') or expected_binding_digest is not None and bound!=expected_binding_digest:raise ValueError('brief_binding_digest_mismatch')
    elif expected_binding_digest is not None:raise ValueError('legacy_brief_requires_regeneration_for_bound_use')
    overflow_bytes(result)
    if not isinstance(result.get('budget'),dict):raise ValueError('brief_budget_object_required')
    if result['budget'].get('status') not in ('ready','compacted_with_index'):raise ValueError('brief_mandatory_budget_exceeded')
    if not isinstance(result.get('prompt_body'),dict):raise ValueError('brief_prompt_body_object_required')
    return copy.deepcopy(result['prompt_body'])


def validate_bound_brief(result,expected_digest,expected_binding_digest):
    """Integrity only: a future launch must additionally re-resolve server state."""
    if not isinstance(expected_binding_digest,str) or len(expected_binding_digest)!=64:raise ValueError('expected_binding_digest_required')
    return validate_brief(result,expected_digest,expected_binding_digest)
