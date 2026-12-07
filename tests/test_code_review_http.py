import json,shutil,subprocess,time,unittest
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from tests.step35_fixture import Fixture
from server import BridgeServer


class CodeReviewHTTPTests(unittest.TestCase):
    def setUp(self):
        self.f=Fixture();(self.f.ws/'a.py').write_text('x=2\n')
        self.server=BridgeServer(port=0,data_dir=self.f.store.data_dir,auth_enabled=False);self.server.start_background();self.node=None
    def tearDown(self):
        if self.node:self.node.terminate();self.node.communicate(timeout=10)
        self.server.close();self.f.close()
    def api(self,path,body=None):
        req=Request(self.server.base_url+'/api/tasks/'+self.f.tid+'/'+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        try:
            with urlopen(req,timeout=10) as r:return r.status,json.load(r)
        except HTTPError as e:return e.code,json.load(e)
    def bridge(self,mode='good'):
        if not shutil.which('node'):self.skipTest('node required')
        self.node=subprocess.Popen(['node','tests/step35c_mock_bridge.mjs',str(self.f.store.data_dir/'assistant-jobs'),mode],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
        self.assertEqual(json.loads(self.node.stdout.readline())['host'],'mock')
    def prepare(self,purpose='diff_review'):
        status,r=self.api('review-contexts',self.f.body(purpose=purpose,paths=['a.py']));self.assertEqual(status,200,r);return r['context']
    def submit(self,c):
        b=self.f.body(purpose=c['purpose'],context_id=c['context_id'],confirm_additional_cost=True)
        s,r=self.api('assistant/jobs',b);self.assertEqual(s,200,r);return r['job'],b
    def wait(self,jid):
        end=time.time()+15
        while time.time()<end:
            s,j=self.api('assistant/jobs/'+jid);self.assertEqual(s,200,j)
            if j['state'] not in ('queued','running','cancel_requested'):return j
            time.sleep(.08)
        self.fail('mock review did not settle')
    def test_diff_cache_and_evidence_links_no_writes(self):
        self.bridge();before=(self.f.ws/'a.py').read_bytes();c=self.prepare();one,b=self.submit(c);j=self.wait(one['job_id'])
        self.assertEqual(j['state'],'succeeded',j);self.assertFalse(j['stale']);self.assertEqual(j['result']['authority'],'advisory_review_not_acceptance')
        self.assertEqual(j['result']['findings'][0]['path'],'a.py');self.assertEqual(self.api('assistant/jobs',b)[1]['job']['job_id'],j['job_id'])
        cached=self.wait(self.submit(c)[0]['job_id']);self.assertTrue(cached['cache_hit']);self.assertEqual(cached['usage_attempts'],[])
        self.assertEqual(before,(self.f.ws/'a.py').read_bytes());self.assertEqual(self.f.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
        print('STEP35C_HTTP host=mock server=real_temporary real_model_calls=0 acceptance_overrides=0')
    def test_delivery_review_does_not_change_verified_matrix(self):
        self.f.confirm([self.f.item('evidence_check')]);self.bridge();c=self.prepare('delivery_review')
        before=self.api('delivery-matrix')[1];j=self.wait(self.submit(c)[0]['job_id'])
        self.assertEqual(j['state'],'succeeded',j);self.assertFalse(j['result']['changes_verification'])
        self.assertEqual(self.api('delivery-matrix')[1],before)
    def test_model_cannot_add_green_even_with_repair(self):
        self.bridge('invalid_grade');j=self.wait(self.submit(self.prepare())[0]['job_id'])
        self.assertEqual(j['state'],'failed',j);self.assertEqual(j['error'],'assistant.output_invalid');self.assertEqual(len(j['usage_attempts']),2)
        self.assertTrue(all(x['usage']['total_tokens']==50 for x in j['usage_attempts']))
    def test_inflight_edit_stales_and_cancel_is_not_acceptance(self):
        self.bridge('manual');c=self.prepare();j,_=self.submit(c)
        def blocked(attempt):
            marker=self.f.store.data_dir/'assistant-jobs'/('waiting-'+str(attempt));deadline=time.monotonic()+10
            while time.monotonic()<deadline and not marker.exists():time.sleep(.02)
            self.assertTrue(marker.exists(),'native mock must be observably in flight')
            self.assertEqual(self.api('assistant/jobs/'+j['job_id'])[1]['state'],'running')
        blocked(1);(self.f.ws/'a.py').write_text('x=3\n')
        self.node.stdin.write(json.dumps({'release':1})+'\n');self.node.stdin.flush()
        self.assertTrue(self.wait(j['job_id'])['stale'])
        c=self.prepare();j,_=self.submit(c);blocked(2);self.assertEqual(self.api('assistant/jobs/'+j['job_id']+'/cancel',self.f.body())[0],200)
        self.assertIn(self.wait(j['job_id'])['state'],('cancelled_unknown_upstream','unconfirmed'))
    def test_purpose_and_fence_are_not_interchangeable(self):
        c=self.prepare();body=self.f.body(purpose='delivery_review',context_id=c['context_id'],confirm_additional_cost=True)
        self.assertEqual(self.api('assistant/jobs',body)[0],409)
        self.assertIn(self.api('review-contexts',dict(self.f.body(purpose='diff_review'),epoch=999))[0],(400,409))
        self.assertEqual(self.api('review-contexts',self.f.body(purpose='diff_review',messages=[]))[0],400)
    def test_architecture_http_optional_idempotent_and_old_plan_schema(self):
        from mcp_protocol import TOOL_DEFINITIONS
        schema=next(t['inputSchema'] for t in TOOL_DEFINITIONS if t['name']=='hl_plan')
        self.assertNotIn('architecture_card',schema['properties'])
        lines={k:dict(applicability='not_applicable',text='此项不适用，已经核对范围') for k in ('state','reuse','failure')}
        b=self.f.body(plan_revision=1,expected_attachment_revision=0,lines=lines)
        a=self.api('architecture-cards',b);self.assertEqual(a[0],200,a);self.assertEqual(a,self.api('architecture-cards',b))
        self.assertEqual(self.f.store.planning.get(self.f.tid)['approved_revision'],1)
        self.assertEqual(self.api('architecture-cards')[1]['current']['attachment_revision'],1)

if __name__=='__main__':unittest.main()
