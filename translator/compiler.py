"""Pure v1.3 routing compiler. Coverage is host-owned, claims select supports."""
import copy
import re
from dsh_replay.store import strict_json
from distiller.packet import _refs
from distiller.signals import digest,wire
from .schema import INTENT,OUTCOME,validate
from .stability import settled
from .alignment import criteria_availability,normalize_assessment

REVISION='compiler-v1.3.2'
IR_VERSION='humanloop.semantic-routing/v1'
CATEGORIES=('tool','diff','report','verify')


class CompileError(ValueError):
    def __init__(self,code,path,detail):
        self.code=code;self.path=path
        super().__init__('%s: %s [%s]'%(path,detail,code))


class OpBudgetExceeded(CompileError):
    def __init__(self,count):
        self.count=count
        super().__init__('op_budget','segments','compiled %d operations exceeds 8; rebuild a smaller source prefix'%count)


def error(code,path,detail):raise CompileError(code,path,detail)


def required_group(b):
    return bool(b.get('actions') or b.get('changes') or b.get('decision_cues') or b.get('todo_delta'))


def support_categories(b):
    # Only returned evidence qualifies as .tool. A request alone is not a result.
    tool=_refs(b.get('result_excerpts',[]))
    for a in b.get('actions',[]):
        execution=a.get('execution',{})
        state=execution.get('state') if isinstance(execution,dict) else execution
        if state and state!='pending_result':
            tool.update(r for r in a.get('source_refs',[]) if re.match(r'^E%d:'%a['seq'],r))
    result=dict(tool=sorted(tool),diff=sorted(_refs(b.get('changes',[]))),
                report=sorted(_refs(b.get('decision_cues',[]))|_refs(b.get('todo_delta',[]))))
    # Static facts v2 never assert goal verification. Do not turn exit=0 into one.
    return {k:v for k,v in result.items() if v}


def binding(packet,*,generation=0,source_epoch=0):
    p=copy.deepcopy(packet);claimed=p['identity'].pop('request_hash')
    if digest(p)!=claimed:error('packet_hash','identity.request_hash','packet changed after finalization')
    groups={};supports={};self_reports=set()
    for index,b in enumerate(packet['delta_blocks'],1):
        key='G%d'%index;groups[key]=copy.deepcopy(b)
        for category,refs in support_categories(b).items():supports[key+'.'+category]=refs
        if any(c.get('basis') in ('recorded_reasoning','model_text') for c in b.get('decision_cues',[])):self_reports.add(key+'.report')
    targets={'S%d'%i:copy.deepcopy(n) for i,n in enumerate(packet['tree']['nodes'],1)}
    mapping=dict(groups={g:dict(delta_key=b['delta_key'],coverage_refs=sorted(_refs(b))) for g,b in groups.items()},
                 supports=supports,targets={s:n['id'] for s,n in targets.items()},self_reports=sorted(self_reports))
    return dict(identity=copy.deepcopy(packet['identity']),generation=generation,source_epoch=source_epoch,compiler_revision=REVISION,ir_schema=IR_VERSION,
                mapping_hash=digest(mapping),mapping=mapping,groups=groups,targets=targets)


def model_view(packet,bound=None):
    b=bound or binding(packet);ids={n['id']:s for s,n in b['targets'].items()}
    def strip(v):
        if isinstance(v,list):return [strip(x) for x in v]
        if isinstance(v,dict):return {k:strip(x) for k,x in v.items() if k not in ('source_refs','call_context_refs','refs','evidence_refs','delta_key','owned_event_ids','action_id')}
        return v
    groups=[]
    for g,block in b['groups'].items():
        item=strip(block);item['id']=g
        item['supports']=[h for h in b['mapping']['supports'] if h.startswith(g+'.')]
        groups.append(item)
    tree=dict(nodes=[dict(slot=s,kind=n['kind'],parent=ids.get(n.get('parent_id')),title=n['title'],status=n['status'],
                         writable=n['id'] in packet['tree']['editable_node_ids'] and not settled(n) and not n.get('archived'),stability=n.get('stability','tentative')) for s,n in b['targets'].items()],
              active_path=[ids[x] for x in packet['tree'].get('active_path',[]) if x in ids])
    return dict(task=strip(packet['task']),groups=groups,tree=tree,memory=strip(packet['memory']),
                pending=strip(packet['carry']['pending_calls']),scope=strip(packet['scope']))


def _fields(obj,required,optional,path):
    if not isinstance(obj,dict):error('type',path,'expected object')
    for k in required:
        if k not in obj:error('missing_field',path+'.'+k,'required')
    for k in obj:
        if k not in set(required)|set(optional):error('unknown_field',path+'.'+k,'not allowed')


def _text(x,path,limit=320,minimum=1):
    if not isinstance(x,str) or not minimum<=len(x)<=limit:error('text_length',path,'expected string of %d..%d characters'%(minimum,limit))


def validate_ir(value):
    if isinstance(value,(str,bytes)):
        try:value=strict_json(value.encode('utf-8') if isinstance(value,str) else value)
        except (ValueError,UnicodeError):error('invalid_json','$','expected one strict JSON object')
    v=copy.deepcopy(value)
    _fields(v,['now_caption','segments'],['empty_reason','alignment'],'$');_text(v['now_caption'],'now_caption',60,10)
    if 'empty_reason' in v:_text(v['empty_reason'],'empty_reason')
    if not isinstance(v['segments'],list) or len(v['segments'])>3:error('segment_budget','segments','expected at most 3 segments')
    for i,s in enumerate(v['segments']):
        path='segments[%d]'%i
        _fields(s,['groups','route','title','outcome_line','status','intent_basis','outcome_basis','intent_supports','outcome_supports'],
                ['target','phase_title','attempt_title','switch_reason','ruled_out','uncertainty','abstain'],path)
        for k in ('groups','intent_supports','outcome_supports'):
            if not isinstance(s[k],list) or any(not isinstance(x,str) for x in s[k]) or len(set(s[k]))!=len(s[k]):error('string_list',path+'.'+k,'expected unique strings')
        if not s['groups']:error('empty_groups',path+'.groups','a semantic segment must cover a group')
        for k in ('title','outcome_line'):_text(s[k],path+'.'+k,24 if k=='title' else 320)
        enums=dict(route=['continue_cluster','new_cluster','switch_attempt','new_phase'],status=['in_progress','completed','blocked','partial'],intent_basis=INTENT,outcome_basis=OUTCOME)
        for k,choices in enums.items():
            if s[k] not in choices:error('enum',path+'.'+k,'expected '+','.join(choices))
        for k in ('target','switch_reason','phase_title','attempt_title'):
            if k in s:_text(s[k],path+'.'+k,24 if k.endswith('_title') else 320)
        if 'abstain' in s and type(s['abstain']) is not bool:error('type',path+'.abstain','expected boolean')
        if 'uncertainty' in s:
            u=s['uncertainty'];_fields(u,['kind','note'],[],path+'.uncertainty')
            if u['kind'] not in ('missing_intent','claim_evidence_conflict','evidence_gap'):error('enum',path+'.uncertainty.kind','unknown uncertainty')
            _text(u['note'],path+'.uncertainty.note')
        if 'ruled_out' in s:
            r=s['ruled_out'];_fields(r,['reason','supports'],[],path+'.ruled_out');_text(r['reason'],path+'.ruled_out.reason')
            if not isinstance(r['supports'],list) or not r['supports'] or any(not isinstance(x,str) for x in r['supports']):error('string_list',path+'.ruled_out.supports','nonempty support list required')
        if s['route']=='switch_attempt' and not s.get('switch_reason'):error('switch_reason',path+'.switch_reason','required when switching')
        if 'ruled_out' in s and s['route']!='switch_attempt':error('elimination_scope',path+'.ruled_out','only an actual switch may record elimination')
        if s.get('abstain') and ('uncertainty' not in s or s['route']!='continue_cluster'):error('abstain_shape',path+'.abstain','requires continue_cluster plus uncertainty')
    if not v['segments']:_text(v.get('empty_reason'),'empty_reason')
    if 'alignment' in v:
        a=v['alignment'];_fields(a,['verdict','expected_vs_actual','supports','criterion_ids'],[],'alignment')
        if a['verdict'] not in ('aligned','drifting','blocked','unverified_claim'):error('enum','alignment.verdict','unknown verdict')
        _text(a['expected_vs_actual'],'alignment.expected_vs_actual')
        for k in ('supports','criterion_ids'):
            if not isinstance(a[k],list) or any(not isinstance(x,str) for x in a[k]) or len(set(a[k]))!=len(a[k]):error('string_list','alignment.'+k,'expected unique strings')
    return v


def compile_ir(packet,value,*,bound=None,generation=0,source_epoch=0):
    expected=binding(packet,generation=generation,source_epoch=source_epoch)
    if bound is not None and bound!=expected:error('stale_binding','binding','request, mapping, tree or generation changed')
    b=expected;v=validate_ir(value);nodes={n['id']:copy.deepcopy(n) for n in packet['tree']['nodes']}
    active=list(packet['tree'].get('active_path',[]));previous=None;ops=[];covered=set()
    editable=set(packet['tree']['editable_node_ids']);parents=set(packet['tree']['allowed_new_parent_ids']);created=set()
    def node(s,path):
        if s=='PREVIOUS':ident=previous
        elif s=='ACTIVE':ident=active[-1] if active else None
        elif s=='ROOT':ident=None
        elif s in b['targets']:ident=b['targets'][s]['id']
        else:error('unknown_target',path,'unknown bounded target slot')
        if ident is not None and ident not in nodes:error('unknown_target',path,'target is not available')
        return ident
    def refs(handles,path,groups=None):
        result=set()
        allowed=sorted(h for h in b['mapping']['supports'] if groups is None or h.split('.')[0] in groups)
        for h in handles:
            if h not in b['mapping']['supports']:
                g,_,category=h.partition('.')
                error('missing_support',path,'%s has no %s; received=%s; allowed=%s'%(g,category,wire(handles),wire(allowed)))
            if groups is not None and h.split('.')[0] not in groups:error('support_scope',path,'support belongs to an uncovered group; received=%s; allowed=%s'%(wire(handles),wire(allowed)))
            result.update(b['mapping']['supports'][h])
        return sorted(result)
    def primary(handles,path,groups,code,basis,category=None,self_report=False):
        allowed=sorted(h for h in b['mapping']['supports'] if h.split('.')[0] in groups)
        witnesses=[h for h in allowed if h in b['mapping']['self_reports']] if self_report else [h for h in allowed if category is None or h.endswith('.'+category)]
        # Every context handle was resolved/scoped above; only a genuine primary
        # witness establishes the declared authority. Extra context cannot raise it.
        if not any(h in witnesses for h in handles):
            required='recorded_reasoning/model_text .report' if self_report else ('.'+category if category else 'observed support')
            error(code,path,'basis=%s requires at least one %s; received=%s; primary_allowed=%s; allowed=%s'%(basis,required,wire(handles),wire(witnesses),wire(allowed)))
    def writable(ident,path,parent=False):
        if ident not in nodes or settled(nodes[ident]) or nodes[ident].get('archived') or ident not in ((parents if parent else editable)|created):error('read_only_target',path,'target is frozen or not writable')
    def add_new(ident,kind,parent,base):
        nodes[ident]=dict(id=ident,kind=kind,parent_id=parent,status='active',stability='tentative',**base);created.add(ident)
    for index,s in enumerate(v['segments']):
        path='segments[%d]'%index;gs=s['groups'];start=len(ops)
        indices=[]
        for g in gs:
            if g not in b['groups']:error('unknown_group',path+'.groups','unknown '+g)
            if g in covered:error('duplicate_coverage',path+'.groups',g+' already covered')
            indices.append(int(g[1:]));covered.add(g)
        if indices!=sorted(indices):error('group_order',path+'.groups','groups must be in source order')
        if index and min(indices)<=last_index:error('segment_order',path+'.groups','segments must follow source group order')
        last_index=max(indices)
        if not any(required_group(b['groups'][g]) for g in gs):error('nonsemantic_segment',path+'.groups','boundary-only groups cannot create progress; use empty segments for an empty semantic batch')
        ir=refs(s['intent_supports'],path+'.intent_supports',gs);out=refs(s['outcome_supports'],path+'.outcome_supports',gs)
        if s['intent_basis']=='model_self_report':primary(s['intent_supports'],path+'.intent_supports',gs,'intent_authority',s['intent_basis'],self_report=True)
        if s['intent_basis']=='observed_only':primary(s['intent_supports'],path+'.intent_supports',gs,'intent_authority',s['intent_basis'])
        category=dict(native_tool_result='tool',native_diff='diff',matched_verification='verify',model_self_report='report').get(s['outcome_basis'])
        if category:primary(s['outcome_supports'],path+'.outcome_supports',gs,'outcome_authority',s['outcome_basis'],category,self_report=s['outcome_basis']=='model_self_report')
        if s['status']=='completed' and s['outcome_basis'] not in ('native_tool_result','matched_verification'):error('completion_authority',path+'.status','completion needs native result or scoped verification')
        if s['status']=='completed':
            for g in gs:
                actions=b['groups'][g].get('actions',[])
                if not actions:continue
                last=max(actions,key=lambda a:a['seq']);execution=last.get('execution',{})
                state=execution.get('state') if isinstance(execution,dict) else execution
                if last.get('diagnostic_observed') or state=='pending_result':error('completion_conflicts',path+'.status','completed conflicts with latest diagnostic or pending result')
        rr=sorted(set(ir+out)|set(r for g in gs for r in b['mapping']['groups'][g]['coverage_refs']))
        keys=[b['groups'][g]['delta_key'] for g in gs if required_group(b['groups'][g])];target=node(s.get('target','ACTIVE'),path+'.target')
        base={k:s[k] for k in ('title','outcome_line','intent_basis','outcome_basis')};base['refs']=rr
        uncertainty=s.get('uncertainty');annotation_target=target
        if s.get('abstain'):
            ops.append(dict(op='annotate_uncertainty',target_node_id=target,covered_deltas=keys,refs=rr,**uncertainty))
            previous=target;continue
        readonly_switch=bool(target is not None and s['route']=='switch_attempt' and settled(nodes[target]) and nodes[target]['kind']=='attempt')
        if target is not None and not readonly_switch:writable(target,path+'.target')
        phase=attempt=cluster=None
        if target is not None:
            n=nodes[target]
            if n['kind']=='cluster':cluster=target;attempt=n['parent_id'];phase=nodes[attempt]['parent_id']
            elif n['kind']=='attempt':attempt=target;phase=n['parent_id']
            else:phase=target
        def make_phase():
            if 'ROOT' not in parents:error('parent_permission',path+'.route','ROOT is not writable')
            if not s.get('phase_title') or not s.get('attempt_title'):error('parent_title',path,'new phase requires phase_title and attempt_title')
            p='_p%d'%index;pb=dict(base,title=s['phase_title']);ops.append(dict(op='upsert_phase',temp_id=p,status='active',**pb));add_new(p,'phase',None,pb)
            return p
        def make_attempt(p):
            writable(p,path+'.target',True)
            if not s.get('attempt_title'):error('parent_title',path+'.attempt_title','required to open an attempt')
            a='_a%d'%index;ab=dict(base,title=s['attempt_title']);ops.append(dict(op='open_attempt',temp_id=a,parent_phase_id=p,**ab));add_new(a,'attempt',p,ab)
            return a
        route=s['route']
        if route=='new_phase':phase=make_phase();attempt=make_attempt(phase);cluster=None
        elif route=='switch_attempt':
            if not attempt:error('switch_source',path+'.target','requires an existing attempt or cluster')
            old=attempt;writable(phase,path+'.target',True)
            # The new cluster's result need not belong to the old attempt.
            close=dict(op='close_attempt',attempt_id=old,status='switched',outcome_line=s['switch_reason'],outcome_basis='unknown',refs=rr)
            if 'ruled_out' in s:
                ro=s['ruled_out'];elim=refs(ro['supports'],path+'.ruled_out.supports',gs)
                if any(not h.endswith(('.tool','.diff','.verify')) for h in ro['supports']):error('elimination_authority',path+'.ruled_out.supports','requires empirical evidence, not self-report')
                close['ruled_out_evidence']=dict(reason=ro['reason'],evidence_refs=elim)
            if readonly_switch:
                if 'ruled_out' in s:error('read_only_target',path+'.ruled_out','cannot rewrite elimination of a frozen source')
            else:ops.append(close)
            nodes[old]['stability']='settled'
            for n in nodes.values():
                if n.get('parent_id')==old:n['stability']='settled'
            attempt=make_attempt(phase);cluster=None
            ops.append(dict(op='link_transition',from_attempt_id=old,to_attempt_id=attempt,reason=s['switch_reason'],reason_basis=s['intent_basis'],refs=ir or rr))
        elif route=='new_cluster':
            if not attempt:error('cluster_parent',path+'.target','requires an attempt or cluster')
            cluster=None
        elif route=='continue_cluster' and not cluster:error('cluster_target',path+'.target','requires a writable cluster; bootstrap with new_phase')
        writable(attempt,path+'.target',True)
        c=cluster or '_c%d'%index
        op=dict(op='update_cluster',parent_attempt_id=attempt,status=s['status'],covered_deltas=keys,**base)
        op['cluster_id' if cluster else 'temp_id']=c;ops.append(op)
        if not cluster:add_new(c,'cluster',attempt,base)
        nodes[c]['status']=s['status'];nodes[c]['stability']='settled' if s['status']=='completed' else 'tentative'
        previous=c;active=[phase,attempt,c];annotation_target=c
        if uncertainty:ops.append(dict(op='annotate_uncertainty',target_node_id=annotation_target,covered_deltas=[],refs=rr,**uncertainty))
        if len(ops)-start>5:error('single_group_op_bound',path,'compiler invariant: a segment may emit at most 5 operations')
    missing={g for g,block in b['groups'].items() if required_group(block)}-covered
    if missing:error('uncovered_group','segments','missing '+','.join(sorted(missing)))
    if len(ops)>8:raise OpBudgetExceeded(len(ops))
    criteria={c['id'] for k in ('acceptance','boundaries') for c in packet['task'].get(k,[])}
    confirmed=criteria_availability(packet)=='confirmed'
    a=dict(verdict='no_criteria',criteria_state=[],findings=[],criterion_refs=[],expected_vs_actual='缺少已确认的结构化验收标准；仅呈现已观察进展',evidence_refs=[],suggested_action='continue')
    if confirmed:a['expected_vs_actual']='已提供结构化标准，但本批未提交足以判断目标对齐的结论'
    if 'alignment' in v:
        if not confirmed:error('no_contract','alignment','alignment is host-owned without confirmed criteria')
        x=v['alignment'];ar=refs(x['supports'],'alignment.supports');cr=x['criterion_ids']
        if not cr or not set(cr)<=criteria:error('unknown_criterion','alignment.criterion_ids','must reference confirmed criterion IDs')
        if not ar:error('alignment_support','alignment.supports','nonempty evidence required')
        a.update(verdict=x['verdict'],expected_vs_actual=x['expected_vs_actual'],criterion_refs=cr,evidence_refs=ar,
                 suggested_action='continue' if x['verdict']=='aligned' else 'light_notice')
    proposal=dict(schema_version='humanloop.translator-output/v1',base_tree_version=packet['identity']['base_tree_version'],request_hash=packet['identity']['request_hash'],
                  now_caption=v['now_caption'],ops=ops,alignment_check=a,ask_suggestion=None)
    if not ops:proposal['empty_reason']=v['empty_reason']
    proposal['alignment_check']=normalize_assessment(packet,a)
    return validate(proposal)


def smaller_prefix(packet):
    """Shrink source time, never slice/relabel a compiled proposal or its coverage."""
    i=packet['identity'];after=i['after_seq'];through=i['through_seq'];groups=packet['delta_blocks']
    if through<=after+1:error('indivisible_ops','segments','cannot shrink a single-event prefix')
    catalog={r['ref']:r['observed_seq'] for r in packet['carry']['evidence_catalog']}
    starts=[min([catalog[r] for r in _refs(g) if catalog.get(r,after)>after] or [through]) for g in groups]
    pivot=starts[len(starts)//2]-1 if len(starts)>1 else after+(through-after)//2
    return max(after+1,min(through-1,pivot))
