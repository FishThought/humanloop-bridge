"""As-of read projection. Only a server-bound frozen report can authorize study."""
import copy
import re
import os
from distiller.signals import digest


def validate_snapshot(snapshot,facts):
    cut=snapshot['identity']['semantic_seq']
    if facts.get('snapshot_id')!=snapshot['snapshot_id'] or facts.get('through_seq')!=cut:raise ValueError('verification_fact_snapshot_mismatch')
    if snapshot['tree']['through_seq']!=cut:raise ValueError('verification_tree_cut_mismatch')
    for field in ('artifacts','tool_outcomes','unresolved_issues','pending_calls','verification_observations'):
        if any(x.get('seq') is not None and (type(x['seq']) is not int or x['seq']>cut) for x in facts.get(field,[])):raise ValueError('verification_future_or_unlocated_fact')
    return cut


def verification_view(snapshot,facts,formal_receipts_snapshot=None,current_head_summary=None):
    cut=validate_snapshot(snapshot,facts);raw=snapshot.get('task',{}).get('contract') or snapshot.get('contract') or {}
    experimental=raw.get('origin')=='experiment_counterfactual'
    value=dict(schema_version='humanloop.verification_view/v1',display_snapshot_id=snapshot['snapshot_id'],as_of_seq=cut,
        source_origin='offline_recorded_only' if snapshot.get('provenance','').startswith('recorded') else 'reader_lightweight_only',
        real_user_confirmed=False,contract_origin='experiment_counterfactual' if experimental else 'unconfirmed',criteria=[],
        summary=dict(required_total=0,required_verified=0,all_required_verified=False),current_head_summary=None,
        authority='readonly_verification_view_not_control_gate',task_completion='not_proven',reason_codes=[])
    if current_head_summary is not None:
        value['current_head_summary']=dict(copy.deepcopy(current_head_summary),belongs_to_display_snapshot=False)
    for c in snapshot.get('task',{}).get('acceptance',raw.get('acceptance',[])):
        value['criteria'].append(dict(criterion_id=c['id'],definition_hash=c.get('definition_hash'),kind='legacy_acceptance',text=c.get('text',''),scope=[],required=False,
                                      status='unknown',receipt_refs=[],reason='formal_matching_receipt_not_bound'))
    value['reason_codes'].append('no_trusted_formal_receipts')
    report=formal_receipts_snapshot
    if report is not None:
        if not isinstance(report,dict) or report.get('schema_version')!='humanloop.bound-verification/v1':raise ValueError('formal_verification_schema')
        binding=report.get('binding',{});identity=snapshot['identity']
        expected=dict(scope_id=snapshot['scope_id'],**{k:identity[k] for k in ('dataset_id','tree_run_id','replay_generation','source_epoch')})
        if any(type(binding.get(k)) is not type(v) or binding[k]!=v for k,v in expected.items()):raise ValueError('formal_verification_source_mismatch')
        origin=report.get('origin',{})
        if any(not origin.get(k) for k in ('task_id','run_id','external_session_id')) or type(origin.get('epoch')) is not int:raise ValueError('formal_verification_origin')
        if report.get('report_digest')!=digest(report.get('report')):raise ValueError('formal_verification_integrity')
        frozen=report['report'];contract=frozen['contract']
        if contract.get('status')=='confirmed' or contract.get('content_hash'):
            if contract.get('content_hash')!=digest({k:v for k,v in contract.items() if k!='content_hash'}):raise ValueError('formal_contract_integrity')
        # A confirmed definition may survive suspend/resume; the frozen report binds its effective run.
        if contract.get('status')=='confirmed' and contract.get('task_id')!=origin['task_id']:raise ValueError('formal_verification_contract_origin')
        mapped=report.get('mapped_sequences',{})
        def source_seq(n):
            seq=mapped.get(str(n))
            return seq if type(seq) is int and seq>=0 else None
        report_cut=source_seq(frozen.get('captured_bridge_seq'))
        if report_cut is None or report_cut>cut:
            return value
        if frozen.get('origin')!=origin:raise ValueError('formal_verification_report_origin')
        value.update(source_origin='formal_receipt_bound',task_completion=frozen.get('completion','not_proven'),
                     real_user_confirmed=not experimental and contract.get('status')=='confirmed',
                     contract_origin='experiment_counterfactual' if experimental else 'operator_confirmed' if contract.get('status')=='confirmed' else 'unconfirmed')
        value['criteria']=[];value['reason_codes']=[]
        for item in contract.get('items',[]):
            matches=[]
            for receipt in frozen.get('receipts',[]):
                if (receipt.get('criterion_id'),receipt.get('criterion_definition_hash'),receipt.get('run_id'),receipt.get('epoch'))!=(item['criterion_id'],item['definition_hash'],origin['run_id'],origin['epoch']):continue
                seqs=[source_seq(receipt.get(k)) for k in ('result_seq','captured_seq')]
                if any(x is None or x>cut for x in seqs):continue
                if receipt.get('task_id')!=origin['task_id']:continue
                matches.append(receipt)
            def valid(r):
                execution=r.get('execution_result',{});quality=r.get('scope_quality',{})
                if r.get('receipt_hash')!=digest({k:v for k,v in r.items() if k not in ('receipt_hash','validity')}):return False
                if r.get('pre',{}).get('artifact_versions')!=r.get('post',{}).get('artifact_versions') or not r.get('post',{}).get('artifact_versions'):return False
                return (r.get('kind')=='execution_verification' and r.get('supports_criterion') is True and r.get('validity')=='valid'
                    and execution.get('passed') is True and type(execution.get('exit_code')) is int and execution['exit_code']==0
                    and execution.get('recognized_summary') is True and not execution.get('output_truncated') and not execution.get('failure_markers_observed')
                    and all(quality.get(k) is True for k in ('complete','same_version','no_known_conflict')))
            accepted=[r for r in matches if valid(r)]
            paths={p.replace('\\','/').casefold() for p in item.get('scope',[])}
            root=frozen.get('workspace_root')
            if root:
                for p in item.get('scope',[]):
                    try:paths.add(os.path.relpath(p,root).replace('\\','/').casefold())
                    except ValueError:pass
            def later_write(r):
                return any(a.get('path','').replace('\\','/').casefold() in paths and a.get('seq',-1)>source_seq(r['result_seq']) for a in facts.get('artifacts',[]))
            current_proofs=[r for r in accepted if not later_write(r)]
            status='verified' if current_proofs and value['real_user_confirmed'] else 'stale' if any(later_write(r) or r.get('validity')=='stale' for r in matches) else 'observed_only' if matches else 'not_assessed'
            value['criteria'].append(dict(criterion_id=item['criterion_id'],definition_hash=item['definition_hash'],kind=item['kind'],text=item['text'],
                scope=list(item.get('scope',[])),required=item['kind']=='evidence_check',status=status,
                receipt_refs=[r['receipt_id'] for r in matches],reason=None if status=='verified' else 'independent_current_full_version_receipt_missing',
                truncated_or_failed=status!='verified' and any(r.get('execution_result',{}).get('output_truncated') or not r.get('execution_result',{}).get('passed') for r in matches)))
        value['pending_at_close']=frozen.get('pending_at_close',0)
    required=[c for c in value['criteria'] if c['required']]
    verified=sum(c['status']=='verified' for c in required)
    value['summary']=dict(required_total=len(required),required_verified=verified,all_required_verified=bool(required) and verified==len(required))
    return value


def pivot_candidates(snapshot):
    """Only actual edge refs locate a candidate; never use first descendant ref as a timestamp."""
    cut=snapshot['identity']['semantic_seq'];by={n['id']:n for n in snapshot['tree']['nodes']};out=[]
    rows=[dict(e,kind='transition') for e in snapshot['tree'].get('transitions',[])]
    for dead in snapshot.get('memory',{}).get('ruled_out_attempts',[]):
        rows.append(dict(from_id=dead.get('id'),to_id=dead.get('id'),reason=dead.get('reason'),refs=dead.get('refs',dead.get('evidence_refs',[])),kind='ruled_out',reason_basis='recorded_elimination_evidence'))
    for e in rows:
        refs=e.get('refs',[]);seqs=[]
        for ref in refs:
            match=re.fullmatch(r'E(\d+):\d+',ref) if isinstance(ref,str) else None
            if match and int(match[1])<=cut:seqs.append(int(match[1]))
        if e.get('from_id') not in by or e.get('to_id') not in by or not e.get('reason') or not seqs or len(seqs)!=len(refs):continue
        seq=min(seqs)
        if seq<1:continue
        out.append(dict(node_id=e['to_id'],from_id=e['from_id'],kind=e['kind'],reason=e['reason'],evidence_refs=list(refs),
                        before_cut=seq-1,after_cut=max(seqs),selection_basis='recorded_transition_evidence_boundary_not_optimality_proof',
                        reason_basis=e.get('reason_basis','unknown')))
    return out


def study_eligibility(snapshot,verification,pivots):
    summary=verification['summary'];origin=verification['source_origin'];reasons=[]
    if origin!='formal_receipt_bound':reasons.append('offline_or_unbound_formal_receipts')
    if verification['contract_origin']=='experiment_counterfactual':reasons.append('experiment_not_user_acceptance')
    if not verification['real_user_confirmed']:reasons.append('no_real_user_confirmed_contract')
    if verification['task_completion']!='completed':reasons.append('task_not_normally_completed')
    if verification.get('pending_at_close'):reasons.append('unconfirmed_inflight_at_close')
    if not summary['required_total']:reasons.append('no_confirmed_required_criteria')
    if not summary['all_required_verified']:reasons.append('required_criteria_not_fully_verified')
    bad=any(c['status']=='stale' or c.get('truncated_or_failed') for c in verification['criteria'])
    if bad:reasons.append('expired_truncated_or_failed_receipt')
    accepted=not reasons
    mode='eligible_verified' if accepted and pivots else 'insufficient_structure' if accepted else 'process_browse_only'
    if accepted and not pivots:reasons.append('no_locatable_pivot')
    ids=[c['criterion_id'] for c in verification['criteria'] if c['required']]
    result=dict(schema_version='humanloop.study_eligibility/v1',learning_mode=mode,
        study_scope=dict(kind='task_run' if accepted else 'partial_verified_criteria' if summary['required_verified'] else 'none',criterion_ids=ids,
                         paths=sorted({p for c in verification['criteria'] if c['required'] for p in c['scope']})),
        acceptance_state='all_required_verified' if accepted else 'expired_or_truncated' if bad else 'offline_no_receipts' if origin!='formal_receipt_bound' else 'unconfirmed' if not verification['real_user_confirmed'] else 'partial_verified' if summary['required_verified'] else 'unverified',
        source_origin='experiment_counterfactual' if verification['contract_origin']=='experiment_counterfactual' else 'formal_closed_task' if origin=='formal_receipt_bound' and verification['task_completion']=='completed' else 'formal_active_task' if origin=='formal_receipt_bound' else 'offline_recorded_only',
        reason_codes=reasons,evidence_cut=dict(display_snapshot_id=snapshot['snapshot_id'],through_seq=snapshot['identity']['semantic_seq']),
        pivot_candidates_count=len(pivots),quiz_allowed=mode=='eligible_verified',tutorial_allowed=mode=='eligible_verified',
        explainer_allowed=True,explainer_available=False,study_available=False,
        badge_label='已具备学习资格（仍需持久化前后快照对）' if mode=='eligible_verified' else '无可定位决策拐点' if mode=='insufficient_structure' else '过程浏览态（未验收，不出题）')
    result['eligibility_digest']=digest(result)
    return result
