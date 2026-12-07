"""A single finalization boundary; no post-hash packet mutation is permitted."""
import copy
from distiller.packet import build_input, _refs, safe_short
from distiller.privacy import discover, redact_export
from distiller.signals import digest, wire
from .stability import normalize_stability


class PacketError(ValueError):
    pass


def empty_tree(dataset_id, through_seq):
    return dict(dataset_id=dataset_id, through_seq=through_seq, version=0, nodes=[],
                active_path=[], editable_node_ids=[], allowed_new_parent_ids=['ROOT'])


def frontier(tree, max_nodes=9):
    tree=copy.deepcopy({k:v for k,v in tree.items() if k in ('dataset_id','through_seq','version','nodes','active_path','next_ids','transitions','uncertainties','now_caption')})
    nodes=tree.get('nodes',[])
    ids={n['id']:n for n in nodes}
    if len(ids)!=len(nodes):raise PacketError('duplicate_tree_id')
    try:normalize_stability(nodes)
    except ValueError as e:raise PacketError(str(e))
    keep=set(tree.get('active_path',[])) | {n['id'] for n in nodes if n.get('protected')}
    for ident in list(keep):
        seen=set()
        while ident:
            if ident in seen or ident not in ids:raise PacketError('invalid_tree_ancestry')
            seen.add(ident);keep.add(ident);ident=ids[ident].get('parent_id')
    if len(keep)>max_nodes:raise PacketError('protected_frontier_exceeds_node_limit')
    for n in reversed(nodes):
        if len(keep)>=max_nodes:break
        chain=set();ident=n['id']
        while ident:
            if ident in chain or ident not in ids:raise PacketError('invalid_tree_ancestry')
            chain.add(ident);ident=ids[ident].get('parent_id')
        if len(keep|chain)<=max_nodes:keep.update(chain)
    tree['nodes']=[n for n in nodes if n['id'] in keep]
    for n in tree['nodes']:
        refs=n.get('refs',[])
        if not n.get('protected') and len(refs)>3:
            n['refs']=list(dict.fromkeys(refs[:1]+refs[-2:]));n['omitted_ref_count']=len(refs)-len(n['refs'])
    tree['omitted_nodes']=len(nodes)-len(tree['nodes'])
    tree['editable_node_ids']=[n['id'] for n in tree['nodes'] if n['stability']!='settled' and not n.get('archived')]
    tree['allowed_new_parent_ids']=['ROOT']+[n['id'] for n in tree['nodes'] if n['id'] in tree['editable_node_ids'] and n['kind'] in ('phase','attempt')]
    if 'transitions' in tree:tree['transitions']=[e for e in tree['transitions'] if e['from_id'] in keep and e['to_id'] in keep][-3:]
    if 'uncertainties' in tree:tree['uncertainties']=[e for e in tree['uncertainties'] if e.get('target_id') is None or e['target_id'] in keep][-2:]
    tree.pop('allowed_evidence_refs',None)
    return tree


def validate_contract(contract):
    if contract is None:return None
    if not isinstance(contract,dict) or set(contract)-{'version','origin','confirmed_at','acceptance','boundaries','refs'}:raise PacketError('invalid_contract_fields')
    if type(contract.get('version')) is not int or contract['version']<1:raise PacketError('invalid_contract_version')
    if contract.get('origin') not in ('user_confirmed','experiment_counterfactual'):raise PacketError('invalid_contract_origin')
    if contract.get('confirmed_at') is not None and not isinstance(contract['confirmed_at'],str):raise PacketError('invalid_confirmed_at')
    ids=[]
    for key in ('acceptance','boundaries'):
        if not isinstance(contract.get(key),list):raise PacketError('invalid_contract_items')
        for item in contract[key]:
            if not isinstance(item,dict) or not isinstance(item.get('id'),str) or not isinstance(item.get('text'),str):raise PacketError('invalid_criterion')
            ids.append(item['id'])
    if len(set(ids))!=len(ids):raise PacketError('duplicate_criterion_id')
    return copy.deepcopy(contract)


def _validate_refs_shape(v):
    if isinstance(v,dict):
        for key,x in v.items():
            if key in ('source_refs','call_context_refs','refs','evidence_refs'):
                if not isinstance(x,list) or any(not isinstance(r,str) for r in x):raise PacketError('invalid_ref_list')
            _validate_refs_shape(x)
    elif isinstance(v,list):
        for x in v:_validate_refs_shape(x)


def finalize_translator_packet(engine, after_seq, *, bounded_tree, semantic_memory=None, contract=None,
                               max_packet_bytes=12288, semantic_reserve=4096):
    if type(max_packet_bytes) is not int or max_packet_bytes<1024 or not 0<=semantic_reserve<max_packet_bytes:raise PacketError('invalid_joint_budget')
    contract=validate_contract(contract)
    memory=copy.deepcopy(semantic_memory or {})
    if not isinstance(memory,dict) or set(memory)-{'prior_attempts','ruled_out_attempts','checkpoint_refs'}:raise PacketError('invalid_semantic_memory')
    for v in memory.values():
        if not isinstance(v,list):raise PacketError('invalid_semantic_memory_list')
    tree=frontier(bounded_tree)
    packet,_=build_input(engine,after_seq,tree=tree,max_bytes=max_packet_bytes,defer_finalization=True)
    packet['schema_version']='humanloop.translator-input/v3'
    packet['task']['contract']={k:v for k,v in contract.items() if k not in ('acceptance','boundaries')} if contract else None
    packet['task']['acceptance']=contract['acceptance'] if contract else []
    packet['task']['boundaries']=contract['boundaries'] if contract else []
    tasks=[t for t in engine.tasks if engine.model_task_sources.get(t['seq'],t['text']['text']).strip().lower().strip('。.!！ ') not in ('继续','接着做','continue','resume')]
    if tasks:
        t=tasks[-1]
        packet['task']['effective_goal']=dict(text=safe_short(engine,engine.model_task_sources.get(t['seq'],t['text']['text']),360),source_refs=t['source_refs'])
    packet['memory'].update(memory)
    packet['memory'].setdefault('prior_attempts',[])
    packet['limits'].update(max_output_tokens=2048,max_ops=8)
    for b in packet['delta_blocks']:
        b['delta_key']=dict(group_id=b['id'],revision=b['revision'],after_seq=after_seq,through_seq=packet['identity']['through_seq'])
    catalog={f['ref']:f for e in engine.evidence.values() for f in e['fields']}
    def final():
        packet['identity'].pop('request_hash',None)
        packet['carry']['evidence_catalog']=[]
        packet['tree'].pop('allowed_evidence_refs',None)
        _validate_refs_shape(packet)
        refs=_refs(packet)
        if not refs<=set(catalog):raise PacketError('dangling_evidence_reference')
        if any(catalog[r]['observed_seq']>engine.cursor for r in refs):raise PacketError('future_evidence_reference')
        packet['carry']['evidence_catalog']=[dict(ref=r,observed_seq=catalog[r]['observed_seq']) for r in sorted(refs)]
        packet['tree']['allowed_evidence_refs']=sorted(refs)
        discover(engine.redactor,packet)
        result=redact_export(engine.redactor,packet)
        result['privacy']=dict(mode='experiment_scoped_hmac',coverage='known_values_and_labeled_patterns_not_guaranteed_complete')
        result['identity']['request_hash']=digest(result)
        return result
    trimmed_context=trimmed_prior=0
    while True:
        result=final();size=len(wire(result).encode('utf-8'))
        if size<=max_packet_bytes:break
        if packet['carry']['context_only_blocks']:
            packet['carry']['context_only_blocks'].pop(0);trimmed_context+=1
        elif any(not p.get('protected') for p in packet['memory']['prior_attempts']):
            for i,p in enumerate(packet['memory']['prior_attempts']):
                if not p.get('protected'):del packet['memory']['prior_attempts'][i];trimmed_prior+=1;break
        else:break
    # Reference-catalog bytes caused by semantic state count as part of its cost.
    static=copy.deepcopy(result);static['tree']=empty_tree(engine.dataset_id,after_seq)
    for k in ('contract','acceptance','boundaries'):static['task'].pop(k,None)
    for k in ('prior_attempts','ruled_out_attempts','checkpoint_refs'):static['memory'].pop(k,None)
    static_refs=_refs(static)
    static['carry']['evidence_catalog']=[r for r in static['carry']['evidence_catalog'] if r['ref'] in static_refs]
    static_bytes=len(wire(static).encode('utf-8'))
    budget=dict(status='ready' if size<=max_packet_bytes else 'packet_too_large',input_bytes=size,max_input_bytes=max_packet_bytes,
                static_bytes=static_bytes,static_target_bytes=max_packet_bytes-semantic_reserve,semantic_reserve=semantic_reserve,
                trimmed_context=trimmed_context,trimmed_prior=trimmed_prior,actual_api_calls=0)
    return result,budget
