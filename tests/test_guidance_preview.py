import json
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from tests.step35_fixture import Fixture
from server import BridgeServer


class GuidancePreviewHTTPTests(unittest.TestCase):
    def setUp(self):
        self.f=Fixture();self.server=BridgeServer(port=0,data_dir=self.f.store.data_dir,auth_enabled=False);self.server.start_background();self.node=None
    def tearDown(self):
        if self.node:self.node.terminate();self.node.communicate(timeout=10)
        self.server.close();self.f.close()
    def api(self,path,body=None):
        request=Request(self.server.base_url+'/api/tasks/'+self.f.tid+'/'+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        try:
            with urlopen(request,timeout=10) as r:return r.status,json.load(r)
        except HTTPError as e:return e.code,json.load(e)
    def bridge(self,mode='good'):
        if not shutil.which('node'):self.skipTest('Node required')
        self.node=subprocess.Popen(['node','tests/step35b_mock_bridge.mjs',str(self.f.store.data_dir/'assistant-jobs'),mode],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
        self.assertEqual(json.loads(self.node.stdout.readline())['host'],'mock')
    def prepare(self,text='保持兼容，先核对再修改'):
        status,r=self.api('decision-contexts',self.f.body(guidance=text));self.assertEqual(status,200,r);return r['context']
    def submit(self,context):
        b=self.f.body(purpose='guidance_preview',context_id=context['context_id'],confirm_additional_cost=True)
        status,r=self.api('assistant/jobs',b);self.assertEqual(status,200,r);return r['job'],b
    def wait(self,jid):
        deadline=time.time()+15
        while time.time()<deadline:
            status,j=self.api('assistant/jobs/'+jid);self.assertEqual(status,200,j)
            if j['state'] not in ('queued','running','cancel_requested'):return j
            time.sleep(.08)
        self.fail('preview fixture did not settle')
    def test_full_preview_cache_no_auto_enable_or_delivery(self):
        self.bridge();c=self.prepare();one,b=self.submit(c);j=self.wait(one['job_id'])
        self.assertEqual(j['state'],'succeeded',j);self.assertFalse(j['stale'])
        self.assertEqual(j['result']['simulation_kind'],'advisory_preview');self.assertEqual(len(j['result']['predictions']),3)
        self.assertFalse(self.api('assistant')[1]['settings']['enabled'])
        self.assertEqual(self.api('assistant/jobs',b)[1]['job']['job_id'],j['job_id'])
        second,_=self.submit(c);cached=self.wait(second['job_id'])
        self.assertTrue(cached['cache_hit']);self.assertEqual(cached['attempts'],0);self.assertEqual(cached['usage_attempts'],[])
        self.assertEqual(cached['cache_source_job_id'],j['job_id'])
        self.assertEqual(j['usage_attempts'][0]['usage']['total_tokens'],50)
        self.assertEqual(self.f.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
        self.assertEqual(self.f.store.planning.get(self.f.tid)['phase'],'running')
        print('STEP35B_HTTP host=mock server=real_temporary calls=advisory_only real_model_calls=0')
    def test_one_structural_repair_both_attempts_billed(self):
        self.bridge('repair');j=self.wait(self.submit(self.prepare())[0]['job_id'])
        self.assertEqual(j['state'],'succeeded',j);self.assertEqual(j['attempts'],2);self.assertEqual(len(j['usage_attempts']),2)
        self.assertTrue(all(x['usage']['total_tokens']==50 for x in j['usage_attempts']))
    def test_cancel_no_worker_guidance_and_unknown_usage_not_zero(self):
        self.bridge('slow');one,_=self.submit(self.prepare())
        time.sleep(.15)
        status,r=self.api('assistant/jobs/'+one['job_id']+'/cancel',self.f.body());self.assertEqual(status,200,r)
        j=self.wait(one['job_id']);self.assertIn(j['state'],('cancelled_unknown_upstream','unconfirmed'))
        for a in j['usage_attempts']:
            if a['missing_usage']:self.assertIsNone(a['usage']['total_tokens'])
        self.assertEqual(self.f.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
    def test_workspace_drift_inflight_result_is_only_stale(self):
        self.bridge('slow');c=self.prepare();j,_=self.submit(c)
        time.sleep(.15);(self.f.ws/'a.py').write_text('x=2')
        out=self.wait(j['job_id']);self.assertTrue(out['stale'])
        status,r=self.api('assistant/jobs',self.f.body(purpose='guidance_preview',context_id=c['context_id'],confirm_additional_cost=True));self.assertEqual(status,409,r)
    def test_tool_output_rejected_and_C_requires_own_context(self):
        self.bridge('tool');j=self.wait(self.submit(self.prepare())[0]['job_id'])
        self.assertEqual(j['state'],'failed',j);self.assertEqual(j['error'],'UNEXPECTED_TOOL_OUTPUT')
        status,r=self.api('assistant/jobs',self.f.body(purpose='diff_review',context_id='unknown',confirm_additional_cost=True));self.assertEqual(status,404,r);self.assertEqual(r['error'],'review.context_unknown')
    def test_expired_missing_consent_and_unfenced_requests(self):
        c=self.prepare()
        status,_=self.api('assistant/jobs',self.f.body(purpose='guidance_preview',context_id=c['context_id']));self.assertEqual(status,400)
        b=self.f.body(guidance='x');b['epoch']+=1;self.assertIn(self.api('decision-contexts',b)[0],(400,409))
        status,r=self.api('decision-contexts',self.f.body(guidance='x',messages=[]));self.assertEqual(status,400,r)

if __name__=='__main__':unittest.main()
