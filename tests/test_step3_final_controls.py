import copy,json,unittest
from urllib.request import Request,urlopen
from urllib.error import HTTPError
import test_step31_control as control_fixture
import test_step32_branch_build as branch_fixture
from server import BridgeServer
from translator.source_map import NativeSourceMap


class OperatorFenceTests(unittest.TestCase):
    def setUp(self):
        self.f=control_fixture.ControlTests();self.f.setUp()
        self.server=BridgeServer(port=0,data_dir=self.f.s.data_dir,auth_enabled=False);self.server.start_background()
    def tearDown(self):self.server.close();self.f.tearDown()
    def post(self,path,body):
        try:
            with urlopen(Request(self.server.base_url+path,data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})) as r:return r.status,json.load(r)
        except HTTPError as e:return e.code,json.load(e)
    def body(self,request):
        h=self.f.rt.binding(self.f.h)['host']
        return dict(request_id=request,run_id=h['active_run_id'],epoch=h['activation_epoch'],expected_binding_revision=h['binding_revision'])
    def test_configure_requires_revision_and_retries_once(self):
        path='/api/sessions/'+self.f.tid+'/workflow/configure';body=self.body('configure');body['max_steps']=3
        missing=dict(body);missing.pop('expected_binding_revision')
        self.assertEqual(self.post(path,missing)[0],400)
        a=self.post(path,body);self.assertEqual(a[0],200,a);self.assertEqual(a,self.post(path,body))
        body['max_steps']=4;self.assertEqual(self.post(path,body)[0],400)
    def test_decide_binds_decision_id_and_preserves_gate(self):
        f=self.f;f.apply('pause')
        cid=f.s.planning.checkpoint(f.tid,1,[dict(step_id='S1',status='in_progress',summary='test')],['S1'],title='test',problem='p',plan='p')
        body=dict(self.body('decision'),decision_id='decision',checkpoint_id=cid,plan_revision=1,action='continue')
        bad=dict(body,decision_id='different');self.assertEqual(self.post('/api/sessions/'+f.tid+'/workflow/decide',bad)[0],400)
        result=self.post('/api/sessions/'+f.tid+'/workflow/decide',body)
        self.assertEqual(result[0],200,result);self.assertTrue(result[1]['decision']['requires_explicit_continue'])
        self.assertEqual(f.c.state(f.tid)['gate'],'gate_blocked')
        self.assertEqual(result,self.post('/api/sessions/'+f.tid+'/workflow/decide',body))
    def test_delete_requires_complete_fence_and_replays_after_deletion(self):
        f=self.f;h=f.rt.binding(f.h)['host'];body=dict(request_id='delete',force=True,expected_binding_revision=h['binding_revision'],expected_epoch=h['activation_epoch'],expected_run_id=h['active_run_id'])
        missing=dict(body);missing.pop('expected_epoch');path='/api/tasks/'+f.tid+'/delete'
        self.assertEqual(self.post(path,missing)[0],400)
        one=self.post(path,body);self.assertEqual(one[0],200,one);self.assertEqual(one,self.post(path,body))
    def test_recorded_control_never_accepted(self):
        body=dict(self.body('recorded'),recorded_only=True)
        self.assertEqual(self.post('/api/sessions/'+self.f.tid+'/workflow/configure',body)[0],400)
    def test_new_action_retries_across_epoch_change(self):
        f=self.f;h=f.rt.register('empty',workspace_dir=str(f.ws));draft=f.rt.create(h['host_key'],'draft','goal','draft',h['binding_revision'],activate=False)
        body=dict(action='start',request_id='start-http',expected_binding_revision=h['binding_revision'],expected_epoch=h['activation_epoch'],expected_run_id=None)
        path='/api/tasks/'+draft['task_id']+'/actions';one=self.post(path,body)
        self.assertEqual(one[0],200,one);self.assertEqual(one,self.post(path,body))


class CorrelatedReceiptTests(unittest.TestCase):
    def test_only_exact_native_evidence_confirms_last_two_stages(self):
        f=branch_fixture.BranchBuildTests();f.setUp()
        try:
            rt=f.b.rt;host=rt.binding(f.b.host)['host'];run=rt.data('runs',host['active_run_id'])
            with rt.tx():delivery=rt.queue_delivery(host,rt.task(f.b.tid),'fixture',request_id='fixture-delivery')
            ident=f.r.snap['identity'];origin=dict(external_session_id=host['external_session_id'],task_id=f.b.tid,run_id=run['run_id'],epoch=run['epoch'])
            f.readers.sources['test']['native_binding']=origin;rt.receipt_provider=f.readers.receipt_for
            self.assertEqual(rt.controls.state(f.b.tid)['delivery_receipt']['replied'],'unconfirmed')
            m=NativeSourceMap(f.r.store);a=dict(origin,native_seq=10,source_seq=1,scope_id=f.r.snap['scope_id'],**{k:ident[k] for k in ('dataset_id','tree_run_id','replay_generation','source_epoch')})
            a=m.bind(a);b=m.bind(dict(a,native_seq=11,source_seq=2));m.event(a,delivery['delivery_id'],'consumed');m.event(b,delivery['delivery_id'],'reply_completed')
            result=rt.controls.state(f.b.tid)['delivery_receipt'];self.assertEqual(result['replied'],'confirmed');self.assertEqual(result['tree_updated'],'confirmed')
            f.readers.sources['test']['native_binding']=dict(origin,epoch=origin['epoch']+1)
            self.assertEqual(rt.controls.state(f.b.tid)['delivery_receipt']['replied'],'unconfirmed')
        finally:f.tearDown()


class IndexedMappingTests(unittest.TestCase):
    def test_neighbor_queries_use_primary_index_and_reject_inversion(self):
        from translator.snapshots import SnapshotStore
        store=SnapshotStore(None);m=NativeSourceMap(store)
        try:
            a=dict(external_session_id='s',task_id='t',run_id='r',epoch=1,native_seq=10,source_seq=20,scope_id='scope',dataset_id='d',tree_run_id='tr',replay_generation=0,source_epoch=0)
            for native,source in ((0,0),(10,20),(20,40)):m.bind(dict(a,native_seq=native,source_seq=source))
            with self.assertRaisesRegex(ValueError,'non_monotonic'):m.bind(dict(a,native_seq=15,source_seq=19))
            m.bind(dict(a,native_seq=15,source_seq=30))
            plans=store.db.execute('EXPLAIN QUERY PLAN SELECT source_seq FROM native_source_map WHERE origin=? AND native_seq<? ORDER BY native_seq DESC LIMIT 1',(m.origin(a),15)).fetchall()
            self.assertTrue(any('SEARCH' in row[-1].upper() for row in plans))
        finally:store.close()

if __name__=='__main__':unittest.main()
