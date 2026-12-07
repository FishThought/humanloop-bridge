"""Zero-model views over exactly one semantic snapshot."""
import copy
from .glossary import glossary
from .verification_view import verification_view,pivot_candidates,study_eligibility
from .storyline import compile_storyline


def legacy_verification(view):
    return dict(criteria_status='confirmed' if view['real_user_confirmed'] else 'unconfirmed',contract_origin=view['contract_origin'],
        verified=view['summary']['required_verified'],total=view['summary']['required_total'] if view['real_user_confirmed'] else None,
        criteria=[dict(criterion_id=c['criterion_id'],text=c['text'],state='verified' if c['status']=='verified' else 'expired' if c['status']=='stale' else 'unverified',evidence_refs=c['receipt_refs']) for c in view['criteria']],
        authority=view['authority'])


def project_step4(snapshot,facts,formal_receipts_snapshot=None):
    v=verification_view(snapshot,facts,formal_receipts_snapshot);pivots=pivot_candidates(snapshot)
    story=compile_storyline(snapshot,facts);story['verification']=legacy_verification(v)
    # Existing experimental evaluator remains intact for historical ablations; main views do not inherit its green labels.
    for row in story['routes']:
        if row['outcome_basis']=='matched_verification':row['evidence_label']='验证主张，正式凭证见产物与核验'
    existing={x['node_id'] for x in story['unverified_claims']}
    for n in snapshot['tree']['nodes']:
        if n.get('outcome_basis')=='matched_verification' and n['id'] not in existing:
            story['unverified_claims'].append(dict(node_id=n['id'],title=n['title'],outcome_line=n.get('outcome_line',''),
                                                  evidence_label='节点验证主张不代替正式条款凭证',evidence_refs=n.get('refs',[])))
    artifacts=[]
    for a in facts.get('artifacts',[]):
        refs=set(a.get('source_refs',[]))
        artifacts.append(dict(copy.deepcopy(a),node_ids=[n['id'] for n in snapshot['tree']['nodes'] if refs&set(n.get('refs',[]))]))
    dead=[]
    cut=snapshot['identity']['semantic_seq']
    import re
    for item in snapshot.get('memory',{}).get('ruled_out_attempts',[]):
        refs=item.get('evidence_refs',item.get('refs',[]))
        valid=[r for r in refs if isinstance(r,str) and re.fullmatch(r'E\d+:\d+',r) and int(r[1:].split(':')[0])<=cut]
        if valid:dead.append(dict(copy.deepcopy(item),evidence_refs=valid))
    return dict(schema_version='humanloop.step4-view/v1',display_snapshot_id=snapshot['snapshot_id'],through_seq=cut,
        verification_view=v,study_eligibility=study_eligibility(snapshot,v,pivots),
        views=dict(storyline=story,artifacts=dict(items=artifacts,criteria=v['criteria'],unresolved_issues=copy.deepcopy(facts.get('unresolved_issues',[]))),
                   pivots=dict(candidates=pivots,ruled_out_attempts=dead,notice='当时采用的路线及观察，不代表唯一正确答案')),
        glossary=glossary(),evidence_guide_rules_revision='evidence-guide/v1',extra_model_calls=0,
        capabilities=dict(storyline_explain=False,study_guide_generate=False,study_guide_followup=False))
