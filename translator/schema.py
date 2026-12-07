"""Strict small domain protocol, intentionally without external dependencies."""
import copy
from dsh_replay.store import strict_json

INTENT=['model_self_report','observed_only','inferred']
OUTCOME=['native_tool_result','native_diff','matched_verification','model_self_report','unknown']
VERDICTS=['aligned','unverified_claim','drifting','blocked','no_criteria']
ACTIONS=['continue','light_notice','suggest_ask_after_step','suggest_pause_before_next']
RULES={
 'upsert_phase':dict(required=['title','status','outcome_line','intent_basis','outcome_basis','refs'],optional=['phase_id','temp_id','verification'],enums=dict(status=['active','completed','paused','abandoned'])),
 'open_attempt':dict(required=['temp_id','parent_phase_id','title','outcome_line','intent_basis','outcome_basis','refs'],optional=[],enums={}),
 'close_attempt':dict(required=['attempt_id','status','outcome_line','outcome_basis','refs'],optional=['ruled_out_evidence'],enums=dict(status=['advanced','switched','blocked','abandoned'])),
 'update_cluster':dict(required=['parent_attempt_id','title','status','outcome_line','intent_basis','outcome_basis','covered_deltas','refs'],optional=['cluster_id','temp_id','verification'],enums=dict(status=['in_progress','completed','blocked','partial'])),
 'link_transition':dict(required=['from_attempt_id','to_attempt_id','reason','reason_basis','refs'],optional=[],enums=dict(reason_basis=INTENT)),
 'annotate_uncertainty':dict(required=['target_node_id','kind','note','covered_deltas','refs'],optional=['empty_reason'],enums=dict(kind=['missing_intent','claim_evidence_conflict','evidence_gap'])),
}


def fields(v,required,optional=()):
    if not isinstance(v,dict) or set(required)-set(v) or set(v)-set(required)-set(optional):raise ValueError('invalid_fields:'+','.join(required))


def text(v,limit=320,minimum=1):
    if not isinstance(v,str) or not minimum<=len(v)<=limit:raise ValueError('invalid_text_length')


def refs(v):
    if not isinstance(v,list) or any(not isinstance(r,str) or not r for r in v) or len(set(v))!=len(v):raise ValueError('invalid_refs')


def validate(value):
    if isinstance(value,(str,bytes)):value=strict_json(value.encode('utf-8') if isinstance(value,str) else value)
    v=copy.deepcopy(value)
    fields(v,['schema_version','base_tree_version','request_hash','now_caption','ops','alignment_check','ask_suggestion'],['empty_reason'])
    if v['schema_version']!='humanloop.translator-output/v1' or type(v['base_tree_version']) is not int or v['base_tree_version']<0:raise ValueError('invalid_output_identity')
    text(v['request_hash'],64,64);text(v['now_caption'],60,10)
    if not isinstance(v['ops'],list) or len(v['ops'])>8:raise ValueError('invalid_ops_count')
    for op in v['ops']:
        if not isinstance(op,dict) or op.get('op') not in RULES:raise ValueError('unknown_operation')
        rule=RULES[op['op']];fields(op,['op']+rule['required'],rule['optional'])
        for k,allowed in rule['enums'].items():
            if op[k] not in allowed:raise ValueError('invalid_enum:'+k)
        for k,x in op.items():
            if k in ('op','covered_deltas','verification','ruled_out_evidence','refs'):continue
            if k=='target_node_id' and x is None:continue
            text(x,24 if k=='title' else 320)
        for k in ('intent_basis','reason_basis'):
            if k in op and op[k] not in INTENT:raise ValueError('invalid_intent_basis')
        if 'outcome_basis' in op and op['outcome_basis'] not in OUTCOME:raise ValueError('invalid_outcome_basis')
        refs(op['refs'])
        for existing in ('phase_id','cluster_id'):
            if op['op']==('upsert_phase' if existing=='phase_id' else 'update_cluster') and (existing in op)==('temp_id' in op):raise ValueError('exactly_one_existing_or_temp')
        if 'covered_deltas' in op:
            if not isinstance(op['covered_deltas'],list):raise ValueError('invalid_coverage')
            for d in op['covered_deltas']:
                fields(d,['group_id','revision','after_seq','through_seq'])
                if not isinstance(d['group_id'],str) or any(type(d[k]) is not int for k in ('revision','after_seq','through_seq')):raise ValueError('invalid_delta_key')
        if 'verification' in op:
            q=op['verification'];fields(q,['criterion_id','target_version','verification_scope','evidence_refs'])
            for k in ('criterion_id','target_version','verification_scope'):text(q[k])
            refs(q['evidence_refs'])
        if 'ruled_out_evidence' in op:
            q=op['ruled_out_evidence'];fields(q,['reason','evidence_refs']);text(q['reason']);refs(q['evidence_refs'])
            if not q['evidence_refs']:raise ValueError('empty_elimination_evidence')
    a=v['alignment_check']
    fields(a,['verdict','criteria_state','findings','criterion_refs','expected_vs_actual','evidence_refs','suggested_action'],['assessment'])
    if a['verdict'] not in VERDICTS and a['verdict'] is not None or a['suggested_action'] not in ACTIONS:raise ValueError('invalid_alignment_enum')
    if 'assessment' in a:
        meta=a['assessment'];fields(meta,['criteria','state','basis'])
        if meta['criteria'] not in ('confirmed','unconfirmed','absent') or meta['state'] not in ('assessed','not_assessed') or meta['basis'] not in (None,'provided_alignment','deterministic_signal'):raise ValueError('invalid_assessment_enum')
        if meta['state']=='not_assessed':
            if meta['basis'] is not None or a['verdict'] not in (None,'no_criteria'):raise ValueError('assessment_verdict_conflict')
        elif meta['basis'] is None or a['verdict'] in (None,'no_criteria'):raise ValueError('assessment_verdict_conflict')
        if meta['criteria']=='confirmed' and a['verdict']=='no_criteria':raise ValueError('confirmed_contract_not_missing')
    if a['verdict'] is None and (a.get('assessment')!=dict(criteria='confirmed',state='not_assessed',basis=None)):raise ValueError('null_verdict_requires_confirmed_unassessed')
    if a['verdict'] is None and (a['criteria_state'] or a['criterion_refs']):raise ValueError('unassessed_cannot_claim_criteria')
    text(a['expected_vs_actual']);refs(a['criterion_refs']);refs(a['evidence_refs'])
    if not isinstance(a['criteria_state'],list) or not isinstance(a['findings'],list):raise ValueError('invalid_findings')
    for q in a['criteria_state']:
        fields(q,['criterion_id','state','evidence_refs'])
        if q['state'] not in ('unknown','progressing','verified','violated'):raise ValueError('invalid_criterion_state')
        text(q['criterion_id']);refs(q['evidence_refs'])
    for q in a['findings']:
        fields(q,['kind','scope_id','note','evidence_refs']);text(q['kind']);text(q['scope_id']);text(q['note']);refs(q['evidence_refs'])
    if v['ask_suggestion'] is not None:
        q=v['ask_suggestion'];fields(q,['urgency','trigger_kind','scope_id','reason','missing_info','draft_question','evidence_refs'])
        if q['urgency'] not in ('after_current_step','before_next_action') or q['trigger_kind'] not in ('missing_intent','boundary_risk','repeated_stuck','unexplained_pivot','unverified_finish'):raise ValueError('invalid_ask_enum')
        for k in ('scope_id','reason','missing_info','draft_question'):text(q[k])
        refs(q['evidence_refs'])
    return v
