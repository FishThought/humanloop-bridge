# coding: utf-8
import copy,json,tempfile,unittest
from pathlib import Path
from translator.storyline import compile_storyline,drill_counts
from translator.reader import ReaderAPI
from translator.snapshots import SnapshotStore
from test_translator_runtime import FixtureClient,run


class StorylineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=SnapshotStore(Path(self.tmp.name)/'snapshots.sqlite3')
        self.run=run(FixtureClient());self.run.enable_snapshots(self.store);self.seed=self.run.latest_snapshot
        self.run.scheduler.resume();assert self.run.tick()
        self.api=ReaderAPI(self.run);self.snapshot=self.store.get(self.run.latest_snapshot['snapshot_id'])
        self.facts=self.run.read_models.on_snapshot(self.snapshot['snapshot_id'])
    def tearDown(self):self.store.close();self.tmp.cleanup()
    def compile(self):return compile_storyline(self.snapshot,self.facts)
    def test_deterministic_read_only_and_zero_extra_calls(self):
        before=copy.deepcopy((self.snapshot,self.facts,self.run.scheduler.memory));calls=len(self.run.client.calls)
        a=self.compile();self.assertEqual(a,self.compile());self.assertEqual(a['extra_model_calls'],0)
        self.assertEqual((self.snapshot,self.facts,self.run.scheduler.memory),before)
        self.assertEqual(calls,len(self.run.client.calls))
    def test_effective_goal_and_phase_fallback(self):
        self.snapshot['task']['effective_goal']=dict(text='只核对所选版本')
        self.assertEqual(self.compile()['goal'],dict(text='只核对所选版本',origin='snapshot_effective_goal'))
        self.snapshot['task']['effective_goal']=None
        self.assertEqual(self.compile()['goal']['text'],self.snapshot['tree']['nodes'][0]['title'])
    def test_empty_seed_does_not_leak_later_goal_or_error(self):
        old=self.store.get(self.seed['snapshot_id']);facts=self.run.read_models.on_snapshot(old['snapshot_id'])
        story=compile_storyline(old,facts)
        self.assertEqual(story['goal']['text'],'目标未记录');self.assertEqual(story['routes'],[])
        self.assertEqual(story['blockers']['label'],'当前快照无未解报错记录')
    def test_reject_other_snapshot_facts(self):
        self.facts['snapshot_id']='wrong'
        with self.assertRaisesRegex(ValueError,'snapshot_mismatch'):self.compile()
    def test_reject_future_fact_cut(self):
        self.facts['through_seq']+=1
        with self.assertRaisesRegex(ValueError,'snapshot_mismatch'):self.compile()
    def test_reject_future_issue_even_if_declared_cut_is_old(self):
        self.facts['unresolved_issues'][0]['seq']=3
        with self.assertRaisesRegex(ValueError,'future_fact'):self.compile()
    def test_reject_future_reference(self):
        self.snapshot['tree']['nodes'][-1]['refs'].append('E3:0')
        with self.assertRaisesRegex(ValueError,'future_evidence'):self.compile()
    def test_routes_use_source_sequence_not_reverse_node_order(self):
        self.snapshot['tree']['nodes'].reverse()
        story=self.compile();self.assertEqual(story['routes'][0]['node_id'],'P01')
        self.assertEqual(story['routes'][1]['node_id'],'A01')
    def test_closed_attempt_uses_early_child_evidence_not_close_time(self):
        # No future refs: all evidence remains inside this synthetic prefix.
        by={n['id']:n for n in self.snapshot['tree']['nodes']}
        by['A01']['refs']=['E2:0'];by['C01']['refs']=['E0:0']
        a=next(x for x in self.compile()['routes'] if x['node_id']=='A01')
        self.assertEqual(a['earliest_evidence_seq'],0)
    def test_transition_cause_keeps_its_recorded_basis(self):
        n=copy.deepcopy(self.snapshot['tree']['nodes'][1]);n.update(id='A02',refs=['E2:0'])
        self.snapshot['tree']['nodes'].append(n)
        self.snapshot['tree']['transitions']=[dict(from_id='A01',to_id='A02',reason='已记录的转向原因',reason_basis='model_self_report',refs=['E2:0'])]
        row=next(x for x in self.compile()['routes'] if x['node_id']=='A02')
        self.assertEqual(row['switch_reasons'][0]['reason'],'已记录的转向原因')
        self.assertEqual(row['switch_reasons'][0]['reason_basis'],'model_self_report')
    def test_drill_counts_are_local_not_new_semantic_nodes(self):
        counts=drill_counts(self.snapshot['tree'])
        self.assertEqual(counts['A01']['expandable_count'],1)
        self.assertEqual(counts['C01']['expansion_unit'],'证据条目')
        self.assertEqual(len(self.snapshot['tree']['nodes']),3)
        self.assertEqual(next(x for x in self.compile()['routes'] if x['node_id']=='A01')['step_count'],1)
    def test_self_report_completion_never_becomes_verified(self):
        n=self.snapshot['tree']['nodes'][-1];n.update(status='completed',outcome_basis='model_self_report',outcome_line='任务已经全部完成')
        story=self.compile();self.assertEqual(story['verification']['verified'],0)
        self.assertTrue(any(x['node_id']==n['id'] for x in story['unverified_claims']))
        self.assertEqual(story['active_unverified_claim']['evidence_label'],'仅模型自述')
    def test_http200_and_settled_never_become_verified(self):
        n=self.snapshot['tree']['nodes'][1];n.update(stability='settled',outcome_basis='native_tool_result',outcome_line='HTTP 200')
        self.assertEqual(self.compile()['verification']['verified'],0)
        row=next(x for x in self.compile()['routes'] if x['node_id']==n['id'])
        self.assertIn('非验收',row['evidence_label'])
    def test_snapshot_projection_contains_same_version_storyline(self):
        sid=self.snapshot['snapshot_id'];calls=len(self.run.client.calls)
        for focus in ('P01','A01','C01'):
            p=self.api.get('/api/reader/snapshot?id='+sid+'&focus='+focus)
            self.assertEqual(p['snapshot_id'],p['storyline']['display_snapshot_id'])
            self.assertEqual(p['identity']['semantic_seq'],p['storyline']['through_seq'])
        self.assertEqual(calls,len(self.run.client.calls))
    def test_active_issue_preferred_and_omission_is_explicit(self):
        refs=self.snapshot['tree']['nodes'][-1]['refs']
        self.facts['unresolved_issues']=[dict(seq=2,diagnostic='已记录的报错',http=[403],source_refs=refs) for _ in range(5)]
        b=self.compile()['blockers'];self.assertEqual(b['related_count'],5)
        self.assertEqual(len(b['recent']),3);self.assertEqual(b['omitted_count'],2)
        self.assertEqual(b['recent_scope'],'active_evidence')
    def verification_fixture(self):
        self.snapshot['task'].update(contract=dict(origin='experiment_counterfactual',version=1),acceptance=[dict(id='v',text='匹配真实文件版本')])
        n=self.snapshot['tree']['nodes'][1]
        n.update(outcome_basis='matched_verification',verification=dict(criterion_id='v',verification_scope='a.py',target_version='file-sha',evidence_refs=['E2:0']))
        self.facts['artifacts']=[dict(path='a.py',seq=1,version_kind='full_file_sha256',content_sha256='file-sha',source_refs=['E1:0'])]
        self.facts['tool_outcomes']=[dict(seq=2,source_refs=['E2:0'],execution=dict(exit_codes=[0]),diagnostic_observed=False,http_non_2xx=False)]
        return n
    def test_verified_label_requires_independent_matching_version(self):
        n=self.verification_fixture();story=self.compile()
        self.assertEqual(story['verification']['verified'],1)
        row=next(x for x in story['routes'] if x['node_id']==n['id']);self.assertEqual(row['evidence_label'],'已匹配实证验收')
        self.facts['artifacts'][0]['content_sha256']='changed'
        self.assertEqual(self.compile()['verification']['verified'],0)
    def test_one_verified_node_cannot_lend_its_grade_to_wrong_node(self):
        n=self.verification_fixture();bad=copy.deepcopy(n);bad['id']='A02';bad['verification']['target_version']='wrong'
        self.snapshot['tree']['nodes'].append(bad)
        story=self.compile();self.assertEqual(story['verification']['verified'],1)
        row=next(x for x in story['routes'] if x['node_id']=='A02');self.assertEqual(row['evidence_label'],'验证主张尚未获实证核验')


if __name__=='__main__':unittest.main()
