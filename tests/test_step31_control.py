import concurrent.futures,json,tempfile,unittest
from pathlib import Path
from store import BridgeStore


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.ws=Path(self.tmp.name)/'ws';self.ws.mkdir();(self.ws/'a.txt').write_text('before')
        self.s=BridgeStore(Path(self.tmp.name)/'runtime');self.rt=self.s.tasks;self.c=self.rt.controls;self.n=0
        self.h=self.rt.register('host-control-test',workspace_dir=str(self.ws))['host_key']
        self.tid=self.rt.create(self.h,'test','test','create',0)['task_id'];self.ack(False)
        p=self.s.planning.plan(self.tid,[dict(step_id='S1',title='test',done_when='test')],0)
        self.s.planning.decide(self.tid,p['checkpoint_id'],1,'continue','approve')
    def tearDown(self):self.tmp.cleanup()
    def ack(self,busy):
        h=self.rt.binding(self.h)['host'];return self.rt.acknowledge(self.h,h['binding_revision'],busy,'runtime')
    def body(self,action,**kw):
        self.n+=1;s=self.c.state(self.tid)
        return dict(action=action,request_id='r'+str(self.n),**{k:s[k] for k in ('run_id','epoch','binding_revision')},**kw)
    def apply(self,action,**kw):return self.c.apply(self.tid,self.body(action,**kw))
    def pre(self,call='call',name='read',args=None):return self.rt.pre(dict(external_session_id='host-control-test',call_id=call,tool_name=name,tool_input=args or dict(path='a.txt')))
    def test_pause_idempotence_and_gate_blocks(self):
        b=self.body('pause');one=self.c.apply(self.tid,b);self.assertEqual(one,self.c.apply(self.tid,b))
        self.assertFalse(self.pre()['allow']);self.assertEqual(self.c.state(self.tid)['gate'],'gate_blocked')
    def test_stale_fence_and_recorded_rejected(self):
        for key,value in [('run_id','wrong'),('epoch',999),('binding_revision',999),('recorded_only',True)]:
            b=self.body('pause');b[key]=value
            with self.assertRaises(ValueError):self.c.apply(self.tid,b)
    def test_changed_request_content_rejected(self):
        b=self.body('pause');self.c.apply(self.tid,b);b['action']='continue'
        with self.assertRaises(ValueError):self.c.apply(self.tid,b)
    def test_inflight_and_unconfirmed_are_not_success(self):
        self.ack(True);self.assertTrue(self.pre()['allow']);self.apply('pause')
        with self.assertRaisesRegex(ValueError,'still_active'):self.apply('continue')
        self.ack(False);state=self.c.state(self.tid);self.assertEqual(state['inflight_count'],0);self.assertEqual(state['unconfirmed_inflight'],1)
        with self.assertRaisesRegex(ValueError,'explicit_review'):self.apply('continue')
        self.rt.post(dict(host_key=self.h,call_id='call',tool_response=dict(ok=True)))
        self.apply('continue');self.assertEqual(self.c.state(self.tid)['gate'],'running')
    def test_workspace_drift_needs_exact_review(self):
        self.apply('pause');(self.ws/'a.txt').write_text('changed')
        with self.assertRaisesRegex(ValueError,'workspace_drift'):self.apply('continue')
        review=self.apply('workspace_review')['workspace_review'];self.apply('continue',review_workspace_digest=review['digest'])
    def test_guidance_preview_and_duplicate_delivery(self):
        self.apply('pause');pre=self.apply('preflight',text='Test guidance');b=self.body('guide',text='Test guidance',preview_hash=pre['preview_hash'])
        one=self.c.apply(self.tid,b);two=self.c.apply(self.tid,b);self.assertEqual(one,two)
        self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],1)
    def test_changed_guidance_invalidates_preview(self):
        self.apply('pause');pre=self.apply('preflight',text='one')
        with self.assertRaisesRegex(ValueError,'preview_stale'):self.apply('guide',text='two',preview_hash=pre['preview_hash'])
    def test_contract_change_requires_review_and_blocks_write(self):
        self.apply('pause');self.apply('contract',contract=dict(protected_paths=[str(self.ws/'a.txt')]))
        with self.assertRaisesRegex(ValueError,'contract_drift'):self.apply('continue')
        with self.assertRaisesRegex(ValueError,'new_plan_approval'):self.apply('continue',review_contract_version=1)
        p=self.s.planning.plan(self.tid,[dict(step_id='S1',title='test',done_when='test')],1)
        self.s.planning.decide(self.tid,p['checkpoint_id'],2,'continue','approve-new-gate')
        self.apply('continue',review_contract_version=1)
        self.assertFalse(self.pre('w','write',dict(path=str(self.ws/'a.txt')))['allow'])
        self.assertFalse(self.pre('shell','pwsh',dict(command='arbitrary script'))['allow'])
        self.assertTrue(self.pre('read','read',dict(path=str(self.ws/'a.txt')))['allow'])
    def test_delivery_key_survives_repeated_wakeup(self):
        with self.rt.tx():
            a=self.rt.maybe_wakeup_after_decision(self.tid,'C01','continue',request_id='same-decision')
        with self.rt.tx():
            b=self.rt.maybe_wakeup_after_decision(self.tid,'C01','continue',request_id='same-decision')
        self.assertEqual(a['delivery_id'],b['delivery_id'])
    def test_parallel_pause_has_one_revision_winner(self):
        bodies=[self.body('pause') for _ in range(8)]
        def attempt(b):
            try:self.c.apply(self.tid,b);return 1
            except ValueError:return 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:self.assertEqual(sum(pool.map(attempt,bodies)),1)
    def test_new_free_chat_does_not_inherit_gate(self):
        self.apply('pause')
        self.assertTrue(self.rt.pre(dict(external_session_id='free-other',workspace_dir=str(self.ws),call_id='fresh',tool_name='pwsh',tool_input={}))['allow'])
    def test_paused_gate_does_not_dispatch_old_queued_guidance(self):
        with self.rt.tx():self.rt.queue_delivery(self.rt.data('hosts',self.h),self.rt.task(self.tid),'old')
        self.apply('pause');self.ack(False)
        self.assertIsNone(self.rt.delivery(self.h,'runtime')['delivery'])
    def test_contract_change_cancels_queued_not_delivered(self):
        with self.rt.tx():d=self.rt.queue_delivery(self.rt.data('hosts',self.h),self.rt.task(self.tid),'old')
        self.apply('contract',contract=dict(protected_paths=[]))
        self.assertEqual(self.rt.data('deliveries',d['delivery_id'])['status'],'cancelled')
    def test_uncertain_resolution_explicit_new_request(self):
        with self.rt.tx():d=self.rt.queue_delivery(self.rt.data('hosts',self.h),self.rt.task(self.tid),'old')
        self.ack(False);claimed=self.rt.delivery(self.h,'runtime')['delivery']
        self.rt.delivery(self.h,'runtime',claimed['delivery_id'],'uncertain')
        self.assertIsNone(self.rt.delivery(self.h,'runtime')['delivery'])
        result=self.apply('resolve_uncertain',delivery_id=d['delivery_id'],resolution='resend_explicitly')
        self.assertNotEqual(result['delivery']['delivery_id'],d['delivery_id'])
    def test_http_repeated_decision_reuses_delivery(self):
        from server import BridgeServer
        from urllib.request import Request,urlopen
        p=self.s.planning.checkpoint(self.tid,1,[dict(step_id='S1',status='in_progress',summary='test')],['S1'],title='test',problem='test',plan='test')
        h=self.rt.data('hosts',self.h)
        srv=BridgeServer(host='127.0.0.1',port=0,data_dir=self.s.data_dir,auth_enabled=False);srv.start_background()
        body=dict(run_id=h['active_run_id'],epoch=h['activation_epoch'],checkpoint_id=p,plan_revision=1,action='continue',decision_id='http-once',request_id='http-once',expected_binding_revision=h['binding_revision'])
        def post():
            with urlopen(Request(srv.base_url+'/api/sessions/'+self.tid+'/workflow/decide',data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})) as response:return json.load(response)
        try:
            a=post();b=post();self.assertEqual(a['wakeup_delivery']['delivery_id'],b['wakeup_delivery']['delivery_id'])
            self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],1)
        finally:srv.close()

if __name__=='__main__':unittest.main()
