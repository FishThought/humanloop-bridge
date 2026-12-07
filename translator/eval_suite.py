# coding: utf-8
"""Deterministic metrics with denominators; no model judge or invented labels."""
import argparse
import json
from pathlib import Path
from distiller.packet import _refs
from distiller.signals import wire
from .readability import inspect_tree


def rate(n,d,reason='no_eligible_samples'):return dict(numerator=n,denominator=d,value=n/d if d else None,na_reason=None if d else reason)


def boundary_score(predicted,truth,tolerance=3):
    if type(tolerance) is not int or tolerance<0:raise ValueError('invalid_boundary_tolerance')
    # Maximum one-to-one matching, not a greedy double-use of one truth label.
    pairs={}
    def augment(i,seen):
        options=sorted((j for j,t in enumerate(truth) if predicted[i]['kind']==t['kind'] and abs(predicted[i]['seq']-t['seq'])<=tolerance),key=lambda j:abs(predicted[i]['seq']-truth[j]['seq']))
        for j in options:
            if j in seen:continue
            seen.add(j)
            if j not in pairs or augment(pairs[j],seen):pairs[j]=i;return True
        return False
    for i in range(len(predicted)):augment(i,set())
    tp=len(pairs);p=rate(tp,len(predicted));r=rate(tp,len(truth))
    return dict(true_positive=tp,predicted=len(predicted),truth=len(truth),precision=p,recall=r,
                f1=2*tp/(len(predicted)+len(truth)) if truth and predicted else 0 if truth else None,
                na_reason=None if truth else 'no_human_positive_labels',tolerance_seq=tolerance)


def evaluate(records,labels=None):
    commits=[r for r in records if r.get('status')=='committed'];refs=bad=eligible=churn=settled=abstentions=covered=expected=hard_conflicts=0
    before={};boundaries=[];conflicts=[];required=set();coverage=set();seen_packets=set();leaks=fields=0;source_expected=set();source_covered=set()
    for record in commits:
        tree=record['tree'];packet=record['packet'];catalog={x['ref'] for x in packet.get('carry',{}).get('evidence_catalog',[])}
        used=_refs(record.get('proposal',{}));refs+=len(used);bad+=len(used-catalog)
        leaks+=len({f['field'] for f in inspect_tree(tree)});fields+=1+2*len(tree['nodes'])
        for n in tree['nodes']:
            old=before.get(n['id'])
            if old:
                if old.get('stability')!='settled':eligible+=1;churn+=old.get('title')!=n.get('title')
                elif old!=n:settled+=1
        before={n['id']:n for n in tree['nodes']}
        for b in packet.get('delta_blocks',[]):
            if b.get('actions') or b.get('changes') or b.get('decision_cues') or b.get('todo_delta'):required.add(wire(b['delta_key']))
        for op in record.get('proposal',{}).get('ops',[]):
            coverage.update(wire(k) for k in op.get('covered_deltas',[]))
            if op['op']=='annotate_uncertainty' and op.get('covered_deltas'):abstentions+=len(op['covered_deltas'])
            if op['op']=='annotate_uncertainty' and op.get('kind')=='claim_evidence_conflict':conflicts.append(dict(seq=tree['through_seq'],kind='claim_evidence_conflict'))
        import re
        for b in packet.get('delta_blocks',[]):
            if wire(b['delta_key']) in coverage:
                source_covered.update((packet['identity']['dataset_id'],r) for r in _refs(b) if re.match(r'E(\d+):',r) and packet['identity']['after_seq']<int(re.match(r'E(\d+):',r)[1])<=packet['identity']['through_seq'])
        for b in record.get('boundary_markers',[]):
            if b['boundary_kind'] in ('phase_boundary','attempt_boundary'):boundaries.append(dict(seq=tree['through_seq'],kind=b['boundary_kind']))
        a=record.get('proposal',{}).get('alignment_check',{});hard_conflicts+=sum(f.get('kind')=='unverified_finish' for f in a.get('findings',[]))
        for f in a.get('findings',[]):
            if f.get('kind')=='unverified_finish':conflicts.append(dict(seq=tree['through_seq'],kind='unverified_finish'))
    # Include uncommitted distinct required units so a stalled run cannot score 100%.
    for record in records:
        packet=record.get('packet',{});h=packet.get('identity',{}).get('request_hash')
        if h in seen_packets:continue
        seen_packets.add(h)
        for b in packet.get('delta_blocks',[]):
            if b.get('actions') or b.get('changes') or b.get('decision_cues') or b.get('todo_delta'):
                required.add(wire(b['delta_key']))
                import re
                source_expected.update((packet['identity']['dataset_id'],r) for r in _refs(b) if re.match(r'E(\d+):',r) and packet['identity']['after_seq']<int(re.match(r'E(\d+):',r)[1])<=packet['identity']['through_seq'])
    result=dict(schema='humanloop.tree-eval/v1',model_judge=False,committed_batches=len(commits),
        through_seq=commits[-1]['tree']['through_seq'] if commits else None,full_turn_acceptance='not_inferred',
        dangling_reference_rate=rate(bad,refs),increment_coverage=rate(len(required&coverage),len(required)),
        source_fact_reference_coverage=rate(len(source_expected&source_covered),len(source_expected)),
        coverage_unit='group_revision_interval_and_separate_unique_in_prefix_fact_refs_not_attempt_count',
        abstention_rate=rate(abstentions,len(required)),tentative_title_churn=rate(churn,eligible),settled_mutations=settled,
        bare_tool_field_leakage=rate(leaks,fields),hard_unverified_finish_signals=hard_conflicts,
        semantic_conflict_recall=boundary_score(conflicts,labels['conflicts'],labels.get('tolerance_seq',3)) if labels and 'conflicts' in labels else dict(value=None,na_reason='requires_independent_human_conflict_labels'),
        boundary_f1=boundary_score(boundaries,labels['boundaries'],labels.get('tolerance_seq',3)) if labels and 'boundaries' in labels else dict(value=None,na_reason='human_boundary_labels_missing'),
        attempted_through_seq=max((r.get('packet',{}).get('identity',{}).get('through_seq',-1) for r in records),default=None))
    return result


def main():
    p=argparse.ArgumentParser();p.add_argument('--trace',required=True,type=Path);p.add_argument('--labels',type=Path);p.add_argument('--output',required=True,type=Path);a=p.parse_args()
    records=[json.loads(x) for x in a.trace.read_text(encoding='utf-8').splitlines() if x.strip()]
    labels=json.loads(a.labels.read_text(encoding='utf-8')) if a.labels else None
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(evaluate(records,labels),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
if __name__=='__main__':main()
