import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from pathlib import Path
from tests.step35_fixture import Fixture
from server import BridgeServer


class Step35HTTPTests(unittest.TestCase):
    def setUp(self):
        self.f=Fixture();self.server=BridgeServer(port=0,data_dir=self.f.store.data_dir,auth_enabled=False);self.server.start_background();self.node=None
    def tearDown(self):
        if self.node:
            self.node.terminate();self.node.communicate(timeout=10)
        self.server.close();self.f.close()
    def api(self,suffix,body=None):
        req=Request(self.server.base_url+'/api/tasks/'+self.f.tid+'/'+suffix,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        try:
            with urlopen(req,timeout=15) as r:return r.status,json.load(r)
        except HTTPError as e:return e.code,json.load(e)
    def test_receipt_full_http_and_stale(self):
        f=self.f;c=self.api('contracts')[1]['current']
        s,d=self.api('contracts/drafts',f.body(expected_contract_version=c['version'],items=[f.item('evidence_check')]))
        self.assertEqual(s,200,d);d=d['draft']
        s,r=self.api('contracts/confirm',f.body(expected_contract_version=0,draft_id=d['draft_id'],expected_diff_hash=d['diff_hash']))
        self.assertEqual(s,200,r);self.assertFalse(r['requires_plan_review'])
        s,r=self.api('verification/prepare',f.body(expected_contract_version=1,criterion_id='c1',recipe_id='unittest_summary_v1'))
        self.assertEqual(s,200,r);self.assertFalse(r['executes_command'])
        rt=self.server.app.store.tasks
        pre=rt.pre(dict(external_session_id='step35-fixture',call_id='live-fixture',tool_name='pwsh',tool_input=r['ticket']['tool_input']))
        self.assertTrue(pre['allow'])
        actual=subprocess.run([sys.executable,'-m','unittest','discover','-s','tests','-v'],cwd=str(f.ws),capture_output=True,text=True)
        rt.post(dict(host_key=f.host,call_id='live-fixture',tool_response={'exit_code':actual.returncode,'output':actual.stdout+actual.stderr}))
        self.assertEqual(self.api('delivery-matrix')[1]['criteria'][0]['status'],'verified')
        (f.ws/'a.py').write_text('edited')
        self.assertEqual(self.api('delivery-matrix')[1]['criteria'][0]['status'],'stale')
    def test_fences_and_recorded_only_and_no_messages(self):
        for b in [self.f.body(expected_contract_version=0,items=[],recorded_only=True),dict(self.f.body(expected_contract_version=0,items=[]),epoch=100)]:
            self.assertIn(self.api('contracts/drafts',b)[0],(400,409))
        self.assertEqual(self.api('assistant/jobs',self.f.body(messages=['not allowed']))[0],400)
    def test_mock_native_jobs_real_http_no_control_mutation(self):
        if not shutil.which('node'):self.skipTest('Node required')
        directory=self.f.store.data_dir/'assistant-jobs'
        self.node=subprocess.Popen(['node','tests/step35_mock_bridge.mjs',str(directory)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
        self.assertEqual(json.loads(self.node.stdout.readline())['host'],'mock')
        s,r=self.api('assistant/settings',self.f.body(enabled=True,consent_model_calls=True));self.assertEqual(s,200,r)
        context=self.api('assistant')[1]['context']
        body=self.f.body(purpose='contract_draft',context_id=context['context_id'],confirm_additional_cost=True)
        s,r=self.api('assistant/jobs',body);self.assertEqual(s,200,r);jid=r['job']['job_id']
        self.assertEqual(self.api('assistant/jobs',body)[1]['job']['job_id'],jid)
        deadline=time.time()+15
        while time.time()<deadline:
            j=self.api('assistant/jobs/'+jid)[1]
            if j['state'] not in ('queued','running'):break
            time.sleep(.1)
        self.assertEqual(j['state'],'succeeded',j)
        self.assertFalse(j['result']['activates_contract']);self.assertFalse(j['missing_usage'])
        self.assertEqual(self.api('contracts')[1]['current']['version'],0)
        q=self.api('assistant')[1]['questions'][0]
        self.assertEqual(self.api('assistant/answers',self.f.body(question_id=q['question_id'],answer_id='skip'))[0],200)
        self.assertEqual(self.f.store.planning.get(self.f.tid)['phase'],'running')
        print('STEP35_HTTP host=mock server=real_temporary model_calls=0 native_acceptance=not_performed')

if __name__=='__main__':unittest.main()
