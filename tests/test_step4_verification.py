import copy,unittest
from contracts import digest
from tests.step35_fixture import Fixture
from tests.step4_fixture import LocalReader,report_for,close_task
from translator.verification_view import verification_view,study_eligibility,pivot_candidates
from translator.step4 import project_step4
from translator.glossary import glossary,evidence_guide


class Step4VerificationTests(unittest.TestCase):
    def setUp(self):self.r=LocalReader();self.f=Fixture();self.bound=report_for(self.f,self.r)
    def tearDown(self):self.f.close();self.r.close()
    def view(self,index=-1):return verification_view(self.r.values[index],self.r.facts(index),self.bound)
    def eligible(self,index=-1):return study_eligibility(self.r.values[index],self.view(index),pivot_candidates(self.r.values[index]))
    def rehash(self):
        c=self.bound['report']['contract'];c['content_hash']=digest({k:v for k,v in c.items() if k!='content_hash'})
        for r in self.bound['report']['receipts']:r['receipt_hash']=digest({k:v for k,v in r.items() if k not in ('receipt_hash','validity')})
        self.bound['report_digest']=digest(self.bound['report'])
    def test_completed_frozen_report_all_required_verified(self):
        e=self.eligible();self.assertEqual(e['learning_mode'],'eligible_verified');self.assertTrue(e['quiz_allowed'])
        self.assertFalse(e['study_available']);self.assertFalse(e['explainer_available'])
    def test_no_future_green_in_old_snapshot(self):
        v=self.view(0);self.assertEqual(v['summary']['required_verified'],0);self.assertFalse(v['real_user_confirmed'])
        self.assertFalse(self.eligible(0)['quiz_allowed'])
    def test_future_report_does_not_even_change_historical_asof_projection(self):
        s=copy.deepcopy(self.r.values[0]);s['task']['acceptance']=[dict(id='historical',text='当时已记录的标准')]
        before=verification_view(s,self.r.facts(0))
        after=verification_view(s,self.r.facts(0),self.bound)
        self.assertEqual(before,after);self.assertEqual(after['criteria'][0]['criterion_id'],'historical')
    def test_explicit_head_summary_is_not_asof(self):
        v=verification_view(self.r.values[0],self.r.facts(0),self.bound,{'verified':1})
        self.assertFalse(v['current_head_summary']['belongs_to_display_snapshot']);self.assertEqual(v['summary']['required_verified'],0)
    def test_experiment_never_user_acceptance(self):
        s=copy.deepcopy(self.r.values[-1]);s['contract']={'origin':'experiment_counterfactual'}
        v=verification_view(s,self.r.facts(),self.bound);self.assertFalse(v['real_user_confirmed']);self.assertFalse(study_eligibility(s,v,pivot_candidates(s))['quiz_allowed'])
    def test_offline_user_markers_do_not_authorize(self):
        s=copy.deepcopy(self.r.values[-1]);s['task']={'contract':{'origin':'operator_confirmed','confirmed_at':'today'},'user_approved_learning':True}
        v=verification_view(s,self.r.facts());self.assertFalse(v['real_user_confirmed']);self.assertFalse(study_eligibility(s,v,pivot_candidates(s))['quiz_allowed'])
    def test_zero_criteria_and_only_advisory(self):
        for items in ([],[dict(self.bound['report']['contract']['items'][0],kind='advisory')]):
            self.bound['report']['contract']['items']=items;self.rehash();self.assertFalse(self.eligible()['quiz_allowed'])
    def test_completed_without_contract_freezes_as_unknown_not_green(self):
        other=Fixture()
        try:
            rid=close_task(other);report=other.rt.frozen_verification.report(rid)
            snapshot=self.r.values[-1];origin=report['origin'];source={'native_binding':origin}
            bound=other.rt.frozen_verification.bind('unconfirmed',source,snapshot,rid,{str(report['captured_bridge_seq']):8})
            view=verification_view(snapshot,self.r.facts(),bound)
            self.assertFalse(view['real_user_confirmed']);self.assertEqual(view['summary']['required_total'],0)
            self.assertFalse(study_eligibility(snapshot,view,pivot_candidates(snapshot))['quiz_allowed'])
        finally:other.close()
    def test_future_receipt_and_incomplete_mapping_never_verify(self):
        r=self.bound['report']['receipts'][0];self.bound['mapped_sequences'][str(r['result_seq'])]=13
        self.assertFalse(self.eligible()['quiz_allowed'])
    def test_legacy_experimental_green_does_not_reappear_in_new_story(self):
        s=copy.deepcopy(self.r.values[-1]);s['contract']={'origin':'experiment_counterfactual'}
        s['tree']['nodes'][1]['outcome_basis']='matched_verification'
        p=project_step4(s,self.r.facts());self.assertFalse(p['verification_view']['real_user_confirmed'])
        row=next(x for x in p['views']['storyline']['routes'] if x['node_id']=='A1')
        self.assertNotEqual(row['evidence_label'],'已匹配实证验收')
    def test_one_partial_receipt_does_not_cover_second_criterion(self):
        c=copy.deepcopy(self.bound['report']['contract']['items'][0]);c.update(criterion_id='second',definition_hash='other')
        self.bound['report']['contract']['items'].append(c);self.rehash()
        self.assertEqual(self.view()['summary']['required_total'],2);self.assertFalse(self.eligible()['quiz_allowed'])
    def test_active_aborted_and_inflight_cannot_quiz(self):
        for state in ('active','paused','aborted','suspended'):
            self.bound['report']['completion']=state;self.rehash();self.assertFalse(self.eligible()['quiz_allowed'])
        self.bound['report'].update(completion='completed',pending_at_close=1);self.rehash();self.assertFalse(self.eligible()['quiz_allowed'])
    def test_stale_unknown_failed_and_truncated_receipts(self):
        original=copy.deepcopy(self.bound)
        for validity in ('stale','unknown'):
            self.bound=copy.deepcopy(original);self.bound['report']['receipts'][0]['validity']=validity;self.rehash();self.assertFalse(self.eligible()['quiz_allowed'])
        for field in ('output_truncated','failure_markers_observed'):
            self.bound=copy.deepcopy(original);self.bound['report']['receipts'][0]['execution_result'][field]=True;self.rehash();self.assertFalse(self.eligible()['quiz_allowed'])
    def test_verified_recovery_is_not_poisoned_by_earlier_failure(self):
        good=self.bound['report']['receipts'][0];old=copy.deepcopy(good)
        old.update(receipt_id='earlier-failure',result_seq=good['result_seq']-1,captured_seq=good['result_seq']-1,supports_criterion=False,validity='unknown')
        old['execution_result'].update(exit_code=1,passed=False)
        self.bound['report']['receipts'].insert(0,old)
        self.bound['mapped_sequences'][str(old['result_seq'])]=6
        for key in (good['result_seq'],good['captured_seq'],self.bound['report']['captured_bridge_seq']):self.bound['mapped_sequences'][str(key)]=10
        self.rehash();facts=copy.deepcopy(self.r.facts());facts['artifacts']=[dict(path='a.py',seq=8)]
        v=verification_view(self.r.values[-1],facts,self.bound)
        self.assertEqual(v['criteria'][0]['status'],'verified')
        self.assertTrue(study_eligibility(self.r.values[-1],v,pivot_candidates(self.r.values[-1]))['quiz_allowed'])
        facts['artifacts'][0]['seq']=11
        v=verification_view(self.r.values[-1],facts,self.bound)
        self.assertFalse(study_eligibility(self.r.values[-1],v,pivot_candidates(self.r.values[-1]))['quiz_allowed'])
    def test_normal_completion_without_pivot_is_insufficient_structure(self):
        s=copy.deepcopy(self.r.values[-1]);s['tree']['transitions']=[]
        e=study_eligibility(s,self.view(),pivot_candidates(s));self.assertEqual(e['learning_mode'],'insufficient_structure');self.assertFalse(e['quiz_allowed'])
    def test_ruled_out_candidates_need_local_evidence_and_known_nodes(self):
        s=copy.deepcopy(self.r.values[-1]);s['tree']['transitions']=[]
        s['memory']['ruled_out_attempts']=[dict(id='A1',reason='有排除观察',refs=['E4:0'])]
        p=pivot_candidates(s);self.assertEqual(len(p),1);self.assertEqual(p[0]['kind'],'ruled_out')
        s['memory']['ruled_out_attempts'][0]['refs'].append('E99:0');self.assertEqual(pivot_candidates(s),[])
    def test_retained_contract_definition_does_not_borrow_another_task(self):
        c=self.bound['report']['contract'];c.update(run_id='prior-confirmation-run',epoch=0);self.rehash()
        self.assertTrue(self.eligible()['quiz_allowed'])
        c['task_id']='different-task';self.rehash()
        with self.assertRaisesRegex(ValueError,'contract_origin'):self.view()
    def test_source_generation_and_integrity_rejected(self):
        original=copy.deepcopy(self.bound)
        self.bound['binding']['replay_generation']=1
        with self.assertRaisesRegex(ValueError,'source_mismatch'):self.view()
        self.bound=original;self.bound['report']['completion']='changed'
        with self.assertRaisesRegex(ValueError,'integrity'):self.view()
    def test_future_artifact_rejected_and_later_write_stales(self):
        facts=copy.deepcopy(self.r.facts());facts['artifacts']=[dict(path='a.py',seq=13)]
        with self.assertRaisesRegex(ValueError,'future'):verification_view(self.r.values[-1],facts,self.bound)
        facts['artifacts'][0]['seq']=12
        v=verification_view(self.r.values[-1],facts,self.bound);self.assertEqual(v['criteria'][0]['status'],'stale')
    def test_host_next_task_cannot_replace_closed_report(self):
        origin=copy.deepcopy(self.bound['report']['origin']);self.f.rt.create(self.f.host,'next','next','new-task',self.f.rt.data('hosts',self.f.host)['binding_revision'])
        self.assertEqual(self.f.rt.frozen_verification.report(origin['run_id'])['origin'],origin);self.assertTrue(self.eligible()['quiz_allowed'])
    def test_deterministic_projection_zero_models_no_input_mutation(self):
        s=copy.deepcopy(self.r.values[-1]);facts=copy.deepcopy(self.r.facts());before=copy.deepcopy((s,facts,self.bound))
        a=project_step4(s,facts,self.bound);self.assertEqual(a,project_step4(s,facts,self.bound));self.assertEqual(a['extra_model_calls'],0)
        self.assertEqual((s,facts,self.bound),before);self.assertFalse(any(a['capabilities'].values()))
    def test_neutral_glossary_and_guides_preserve_input(self):
        g=glossary();self.assertIn('glossary/v1-',g['glossary_revision']);term=next(x for x in g['entries'] if x['term']=='403')
        self.assertNotIn('缺签名',term['plain_role'])
        raw=dict(type='tool/result',data={'message':{'exitCode':0,'content':'HTTP 403'}});before=copy.deepcopy(raw)
        self.assertIn('403',evidence_guide(raw)['text']);self.assertEqual(raw,before)
        self.assertIn('上下文',evidence_guide({'type':'unknown'})['text'])


if __name__=='__main__':unittest.main()
