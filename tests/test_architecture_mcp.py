import json,unittest
from urllib.request import Request,urlopen
from tests.step35_fixture import Fixture
from server import BridgeServer


class ArchitectureMCPTests(unittest.TestCase):
    def setUp(self):
        self.f=Fixture();self.server=BridgeServer(port=0,data_dir=self.f.store.data_dir,auth_enabled=False);self.server.start_background()
    def tearDown(self):self.server.close();self.f.close()
    def call(self,**extra):
        c=self.f.rt.controls.state(self.f.tid)
        args=dict(session_id=self.f.tid,run_id=c['run_id'],epoch=c['epoch'],plan_revision=1,expected_attachment_revision=0,request_id='agent-architecture',
                  lines={k:dict(applicability='not_applicable',text='该项不适用，已核对当前范围') for k in ('state','reuse','failure')})
        args.update(extra)
        req=Request(self.server.base_url+'/mcp',data=json.dumps(dict(jsonrpc='2.0',id=1,method='tools/call',params={'name':'hl_architecture','arguments':args})).encode(),headers={'Content-Type':'application/json','Accept':'application/json'})
        with urlopen(req,timeout=10) as r:return json.load(r)
    def test_model_can_attach_without_old_plan_schema_or_approval_change(self):
        a=self.call();self.assertNotIn('error',a,a);payload=a['result']['structuredContent']
        self.assertFalse(payload['changes_plan_approval']);self.assertEqual(payload['card']['origin'],'model_self_report_not_verified')
        self.assertEqual(self.call(),a);self.assertEqual(self.f.store.planning.get(self.f.tid)['approved_revision'],1)
    def test_wrong_run_and_unrecognized_fields_rejected(self):
        r=self.call(approved=True)
        self.assertTrue('error' in r or r.get('result',{}).get('isError'),r)
        r=self.call(run_id='wrong-run')
        self.assertTrue('error' in r or r.get('result',{}).get('isError'),r)

    def pre_then_call(self,request,revision=1,attachment=0):
        c=self.f.rt.controls.state(self.f.tid)
        args=dict(session_id=self.f.tid,run_id=c['run_id'],epoch=c['epoch'],plan_revision=revision,
                  expected_attachment_revision=attachment,request_id=request,
                  lines={k:dict(applicability='not_applicable',text='Not applicable for this scoped task') for k in ('state','reuse','failure')})
        before=self.f.store.planning.get(self.f.tid)['admitted_ops']
        pre=self.f.pre(request,'mcp__humanloop__hl_architecture',args)
        self.assertTrue(pre['allow'],pre)
        self.assertEqual(before,self.f.store.planning.get(self.f.tid)['admitted_ops'])
        result=self.call(**args)
        self.assertNotIn('error',result,result);self.assertFalse(result['result'].get('isError'),result)
        self.f.post(request,{'content':'architecture attachment recorded'})
        self.assertEqual(before,self.f.store.planning.get(self.f.tid)['admitted_ops'])
        return result['result']['structuredContent']

    def test_pre_execute_then_mcp_awaiting_review_and_revising(self):
        p=self.f.store.planning.plan(self.f.tid,[dict(step_id='S1',title='test',done_when='observed')],1)
        self.assertEqual(self.f.store.planning.get(self.f.tid)['phase'],'awaiting_review')
        self.pre_then_call('awaiting',revision=2)
        self.f.store.planning.decide(self.f.tid,p['checkpoint_id'],2,'revise_review','revise')
        self.assertEqual(self.f.store.planning.get(self.f.tid)['phase'],'revising')
        self.pre_then_call('revising',revision=2,attachment=1)
        self.assertEqual(self.f.store.planning.get(self.f.tid)['phase'],'revising')

    def test_pre_execute_then_mcp_running_does_not_spend_admission(self):
        self.assertEqual(self.f.store.planning.get(self.f.tid)['phase'],'running')
        result=self.pre_then_call('running')
        self.assertFalse(result['changes_plan_approval'])
        self.assertEqual(self.f.store.planning.get(self.f.tid)['approved_revision'],1)

if __name__=='__main__':unittest.main()
