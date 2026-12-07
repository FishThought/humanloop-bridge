# coding: utf-8
import copy,json,tempfile,unittest
from pathlib import Path
from translator.snapshots import SnapshotStore,SnapshotError
from translator.reader import ReaderAPI
from translator.usage_ledger import normalize
from translator.verification import assess
from translator.readability import inspect_text
from translator.eval_suite import boundary_score,evaluate
from test_translator_runtime import FixtureClient,run


class Step22Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=SnapshotStore(Path(self.tmp.name)/'private.sqlite3')
        self.run=run(FixtureClient());self.run.enable_snapshots(self.store);self.seed=self.run.latest_snapshot
        self.run.scheduler.resume();self.assertTrue(self.run.tick());self.meta=self.run.latest_snapshot
        self.snapshot=self.store.get(self.meta['snapshot_id']);self.services=self.run.read_models;self.api=ReaderAPI(self.run)
    def tearDown(self):self.store.close();self.tmp.cleanup()
    def test_fact_sidecar_does_not_mutate_snapshot_or_semantic_memory(self):
        before=copy.deepcopy(self.snapshot);memory=copy.deepcopy(self.run.scheduler.memory)
        facts=self.services.on_snapshot(self.snapshot['snapshot_id']);self.assertTrue(facts['unresolved_issues'])
        self.assertEqual(self.store.get(self.snapshot['snapshot_id']),before);self.assertEqual(self.run.scheduler.memory,memory)
    def test_old_snapshot_facts_do_not_see_later_error(self):
        facts=self.services.on_snapshot(self.seed['snapshot_id']);self.assertEqual(facts['unresolved_issues'],[])
    def test_full_native_todo_not_packet_four_item_view(self):
        from test_distiller import event,call,result,envelope
        from translator.prefix import PrefixSource
        from translator.fact_store import FactStore
        items=[dict(id=str(i),content='第%d项'%i,status='pending') for i in range(7)]
        raw=[event(0,'user/message',content='核对原生计划'),call(1,name='todo/write',args=dict(todos=items)),result(2,text='ok\nEXIT=0')]
        source=PrefixSource(map(envelope,raw));facts=FactStore(self.store,source,b'x'*32)
        snap=copy.deepcopy(self.snapshot);snap['snapshot_id']='8'*64
        value=facts.get(snap);self.assertEqual(len(value['native_todos']['items']),7)
    def test_snapshot_dashboard_and_usage_are_local(self):
        calls=len(self.run.client.calls)
        for name in ('dashboard','usage','anchors','metrics'):self.api.get('/api/reader/'+name+'?id='+self.snapshot['snapshot_id'])
        self.assertEqual(len(self.run.client.calls),calls)
    def test_immutable_context_anchor(self):
        a=self.services.anchors.create(self.snapshot,'C01');before=copy.deepcopy(a)
        result=self.services.anchors.successors(a,self.snapshot);self.assertEqual(a,before);self.assertTrue(result['anchor_unchanged'])
        self.assertEqual(a['restore_level'],'L1_context_only')
    def test_view_only_anchor_refused(self):
        with self.assertRaises(SnapshotError):self.services.anchors.create(self.snapshot,'view:more')
    def test_future_anchor_not_visible_in_old_snapshot(self):
        self.services.anchors.create(self.snapshot,'C01');self.assertEqual(self.services.anchors.list(self.seed['scope_id'],0),[])
    def test_cjk_short_words_and_filename_search(self):
        snap=copy.deepcopy(self.snapshot);snap['tree']['nodes'][-1].update(title='核对登录握手',outcome_line='login.py返回403')
        self.services.search.index(snap,self.services.on_snapshot(self.snapshot['snapshot_id']))
        for q in ('握手','登录','403','login.py'):
            with self.subTest(q=q):self.assertTrue(self.services.search.query(snap,q)['items'])
    def test_literal_wildcards_not_expanded(self):
        self.assertFalse(self.services.search.query(self.snapshot,'%')['items'])
    def test_search_does_not_see_future_snapshot(self):
        old=self.store.get(self.seed['snapshot_id']);self.assertFalse(self.services.search.query(old,'构建')['items'])
    def test_brief_six_sections_context_only(self):
        anchor=self.services.anchors.create(self.snapshot,'C01');brief=self.services.brief(anchor,self.snapshot)
        self.assertEqual(len(brief['sections']),6);self.assertTrue(brief['context_only']);self.assertIsNone(brief['postscript'])
    def test_new_guidance_redacted_before_export(self):
        anchor=self.services.anchors.create(self.snapshot,'C01');brief=self.services.brief(anchor,self.snapshot,'password=PRIVATE_GUIDANCE_SECRET_123')
        self.assertNotIn('PRIVATE_GUIDANCE_SECRET_123',json.dumps(brief));self.assertEqual(brief['extra_model_calls'],0)
    def test_native_outcome_never_becomes_goal_verification(self):
        facts=self.services.on_snapshot(self.snapshot['snapshot_id']);result=assess(self.snapshot,facts)
        self.assertEqual(result['verified'],0);self.assertEqual(result['criteria_status'],'unconfirmed')
    def test_missing_usage_not_zero(self):
        n=normalize([]);self.assertIsNone(n['output_tokens']);self.assertEqual(n['status'],'missing')
    def test_usage_cache_arithmetic(self):
        n=normalize([dict(inputTokens=10,cacheReadTokens=5,outputTokens=3,totalTokens=18)])
        self.assertEqual(n['input_tokens'],15);self.assertEqual(n['total_tokens'],18)
        n=normalize([dict(inputTokens=10,cacheReadTokens=5,outputTokens=3,totalTokens=13)])
        self.assertEqual(n['input_tokens'],10)
    def test_usage_chunks_not_blindly_summed(self):
        self.assertEqual(normalize([dict(inputTokens=10,outputTokens=3,totalTokens=13)]*2)['status'],'ambiguous_chunk_semantics')
    def test_job_idempotency_and_failed_retry_billed(self):
        class R:pass
        r=R();r.unit_fixture=False;r.tree_run_id='ledger-unit';r.scheduler=self.run.scheduler
        record=dict(job_id='one',status='protocol_failed',attempt_index=0,packet=dict(identity=dict(through_seq=2,request_hash='request')),bridge_result=dict(result=dict(receipt=dict(transport='ctx.llm.prepareCall().stream',dispatch_ms=1,usage_chunks=[dict(inputTokens=10,outputTokens=3,totalTokens=13)]))))
        self.services.usage.record(r,record);self.services.usage.record(r,record)
        second=copy.deepcopy(record);second.update(job_id='two',attempt_index=1);self.services.usage.record(r,second)
        s=self.services.usage.summary(r.tree_run_id);self.assertEqual(s['attempts'],2);self.assertEqual(s['retries'],1);self.assertEqual(s['totals']['total_tokens']['reported_subtotal'],26)
    def test_readability_preserves_task_object_words(self):
        self.assertFalse(inspect_text('检查pwsh解析器与login.py返回403','title'))
        self.assertTrue(inspect_text('pwsh -c STATUS=403','title'))
    def test_boundary_truth_one_to_one(self):
        score=boundary_score([dict(kind='phase_boundary',seq=4),dict(kind='phase_boundary',seq=5)],[dict(kind='phase_boundary',seq=4)])
        self.assertEqual(score['true_positive'],1);self.assertEqual(score['precision']['value'],0.5)
    def test_empty_eval_not_perfect_score(self):
        score=evaluate([]);self.assertIsNone(score['increment_coverage']['value']);self.assertIsNone(score['boundary_f1']['value'])


if __name__=='__main__':unittest.main()
