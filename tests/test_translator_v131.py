import copy
import json
import unittest
from pathlib import Path
from distiller.packet import _refs
from translator.compiler import compile_ir,CompileError
from translator.packet import empty_tree
from translator.reducer import reduce_tree
from translator.schema import validate,VERDICTS
from translator.sentinel import Sentinel
from translator.alignment import assessment_counts
from test_translator_v12 import pack,proposal,rows
from test_translator_v13 import boot,rehash
from test_distiller import envelope
from translator.prefix import PrefixSource
from translator.runner import TranslationRun


def contract(confirmed=True):return dict(version=1,origin='experiment_counterfactual' if confirmed else 'user_confirmed',confirmed_at=None,acceptance=[dict(id='q',text='fixture criterion')],boundaries=[])


def boundary(p):
    b=copy.deepcopy(p['delta_blocks'][0]);b.update(id='boundary',kind='boundary',actions=[],changes=[],decision_cues=[],todo_delta=[],result_excerpts=[])
    b['delta_key']['group_id']='boundary';return b


class FixTests(unittest.TestCase):
    def test_leading_boundary_keeps_raw_group_but_not_semantic_coverage(self):
        p,_=pack();p['delta_blocks'].insert(0,boundary(p));rehash(p);v=boot();s=v['segments'][0]
        s.update(groups=['G1','G2','G3'],intent_supports=['G2.report'],outcome_supports=['G3.tool'])
        q=compile_ir(p,v);self.assertEqual(len(p['delta_blocks']),3)
        keys=[k for op in q['ops'] for k in op.get('covered_deltas',[])]
        self.assertEqual(len(keys),2);self.assertNotIn('boundary',{k['group_id'] for k in keys})
        t,_,_=reduce_tree(empty_tree('fixture',-1),{},p,q);self.assertEqual(t['through_seq'],2)
    def test_pure_boundary_no_change_does_not_create_nodes(self):
        p,_=pack();p['delta_blocks']=[boundary(p)];rehash(p)
        q=compile_ir(p,dict(now_caption='本批只经过边界，没有新增语义事实',segments=[],empty_reason='boundary only'))
        t,_,_=reduce_tree(empty_tree('fixture',-1),{},p,q);self.assertEqual(t['nodes'],[])
    def test_boundary_cannot_create_inferred_fake_progress(self):
        p,_=pack();p['delta_blocks']=[boundary(p)];rehash(p);v=boot();v['segments'][0].update(groups=['G1'],intent_basis='inferred',intent_supports=[],outcome_basis='unknown',outcome_supports=[])
        with self.assertRaisesRegex(CompileError,'nonsemantic_segment'):compile_ir(p,v)
    def test_real_fact_without_refs_is_not_silently_omitted(self):
        p,_=pack();p['delta_blocks'][1]['actions'][0]['source_refs']=[];p['delta_blocks'][1]['result_excerpts']=[];rehash(p)
        v=boot();v['segments'][0].update(outcome_basis='unknown',outcome_supports=[])
        q=compile_ir(p,v)
        with self.assertRaisesRegex(ValueError,'coverage_requires_delta_evidence'):reduce_tree(empty_tree('fixture',-1),{},p,q)
    def test_confirmed_missing_alignment_is_null_unassessed_not_aligned(self):
        p,_=pack(contract=contract());q=compile_ir(p,boot());a=q['alignment_check']
        self.assertIsNone(a['verdict']);self.assertEqual(a['assessment'],dict(criteria='confirmed',state='not_assessed',basis=None))
        t,m,q=reduce_tree(empty_tree('fixture',-1),{},p,q);q,d=Sentinel().apply(p,q)
        self.assertIsNone(q['alignment_check']['verdict']);self.assertFalse(d['visible']);self.assertIsNone(q['ask_suggestion'])
    def test_no_contract_remains_no_criteria(self):
        p,_=pack();a=compile_ir(p,boot())['alignment_check'];self.assertEqual(a['verdict'],'no_criteria');self.assertEqual(a['assessment']['criteria'],'absent')
    def test_unconfirmed_contract_is_not_confirmed(self):
        p,_=pack(contract=contract(False));a=compile_ir(p,boot())['alignment_check'];self.assertEqual(a['verdict'],'no_criteria');self.assertEqual(a['assessment']['criteria'],'unconfirmed')
    def test_no_sixth_verdict_added(self):
        self.assertEqual(VERDICTS,['aligned','unverified_claim','drifting','blocked','no_criteria'])
    def test_null_requires_host_assessment(self):
        p,_=pack();q=proposal(p);q['alignment_check']['verdict']=None
        with self.assertRaisesRegex(ValueError,'null_verdict'):validate(q)
    def test_confirmed_no_criteria_with_explicit_metadata_rejected(self):
        p,_=pack(contract=contract());q=compile_ir(p,boot());q['alignment_check']['verdict']='no_criteria'
        with self.assertRaisesRegex(ValueError,'confirmed_contract'):validate(q)
    def test_assessed_null_is_invalid(self):
        p,_=pack(contract=contract());q=compile_ir(p,boot());q['alignment_check']['assessment'].update(state='assessed',basis='provided_alignment')
        with self.assertRaisesRegex(ValueError,'assessment_verdict_conflict'):validate(q)
    def test_metadata_cannot_claim_other_contract_context(self):
        p,_=pack(contract=contract());q=compile_ir(p,boot());p['task']['contract']=None
        with self.assertRaisesRegex(ValueError,'assessment_contract_mismatch'):reduce_tree(empty_tree('fixture',-1),{},p,q)
    def test_supported_alignment_is_assessed(self):
        p,_=pack(contract=contract());v=boot();v['alignment']=dict(verdict='aligned',expected_vs_actual='本批正在排查构建失败，未确认达标',supports=['G2.tool'],criterion_ids=['q'])
        a=compile_ir(p,v)['alignment_check'];self.assertEqual(a['verdict'],'aligned');self.assertEqual(a['assessment']['state'],'assessed')
    def test_unknown_criterion_still_rejected(self):
        p,_=pack(contract=contract());v=boot();v['alignment']=dict(verdict='aligned',expected_vs_actual='fixture',supports=['G2.tool'],criterion_ids=['invented'])
        with self.assertRaisesRegex(CompileError,'unknown_criterion'):compile_ir(p,v)
    def test_legacy_no_criteria_gets_host_backfill(self):
        p,_=pack(contract=contract());q=proposal(p);q['alignment_check']['verdict']='no_criteria'
        _,_,q=reduce_tree(empty_tree('fixture',-1),{},p,q);self.assertIsNone(q['alignment_check']['verdict'])
    def test_unassessed_cannot_smuggle_verified_criterion(self):
        p,_=pack(contract=contract());q=compile_ir(p,boot())
        q['alignment_check']['criteria_state']=[dict(criterion_id='q',state='verified',evidence_refs=['E2:0'])]
        with self.assertRaisesRegex(ValueError,'unassessed_cannot_claim'):validate(q)
    def test_hard_stuck_overrides_unassessed(self):
        p,_=pack(contract=contract());q=compile_ir(p,boot());s=Sentinel()
        for i in (3,4,5):
            p['delta_blocks'][1]['actions'][0]['source_refs']=['E%d:0'%i];out,_=s.apply(p,q)
        a=out['alignment_check'];self.assertEqual(a['verdict'],'blocked');self.assertEqual(a['assessment']['basis'],'deterministic_signal');validate(out)
    def test_boundary_risk_beats_unassessed(self):
        p,_=pack(contract=contract());q=compile_ir(p,boot())
        p['task']['boundaries']=[dict(id='b',text='fixture protected',protected_paths=['D:/task/a.py'],canonical_paths_confirmed=True)]
        p['delta_blocks'][0]['changes']=[dict(path='D:/task/a.py',source_refs=['E2:0'])]
        out,_=Sentinel().apply(p,q);self.assertEqual(out['alignment_check']['verdict'],'drifting');validate(out)
    def test_stats_do_not_count_confirmed_unassessed_as_missing_criteria(self):
        p,_=pack(contract=contract());q=compile_ir(p,boot());r=dict(status='committed',packet=p,proposal=q)
        c=assessment_counts([r,dict(r,status='protocol_failed')]);self.assertEqual(c['committed'],1);self.assertEqual(c['confirmed_not_assessed'],1);self.assertEqual(c['no_criteria_verdict'],0)
    def test_imperative_model_cannot_write_host_assessment(self):
        class Client:
            def invoke(self,body,on_job=None):
                q=proposal(body['packet']);q['alignment_check']['assessment']=dict(criteria='absent',state='assessed',basis='deterministic_signal')
                return dict(state='succeeded',result=dict(text=json.dumps(q),receipt=dict(transport='unit_fixture',finish_kind='stop')))
        run=TranslationRun(PrefixSource(map(envelope,rows())),Client(),dict(provider='fixture',model='fixture'),first=0,last=2,unit_fixture=True)
        run.scheduler.step();self.assertFalse(run.tick());self.assertEqual(run.scheduler.semantic_committed_seq,-1);self.assertEqual(len(run.records),2)


if __name__=='__main__':unittest.main()
