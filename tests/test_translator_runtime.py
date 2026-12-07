import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from offline_trace.dataset import Redactor
from translator.runner import TranslationRun
from translator.prefix import PrefixSource
from translator.observer import Observer
from translator.review import write_review
from translator.reducer import reduce_tree
from translator.schema import RULES
from translator.packet import finalize_translator_packet
from distiller.core import Distiller
from distiller.signals import wire
from test_distiller import envelope,call,result
from test_translator_v12 import rows,pack,proposal


class FixtureClient:
    def __init__(self,failures=0):self.failures=failures;self.calls=[];self.on_invoke=None
    def invoke(self,body,on_job=None):
        self.calls.append(body)
        if on_job:on_job(body['job_id'])
        if self.on_invoke:self.on_invoke()
        text='not JSON' if len(self.calls)<=self.failures else wire(proposal(body['packet']))
        return dict(state='succeeded',result=dict(text=text,receipt=dict(transport='unit_fixture',finish_kind='stop')))
    def cancel(self,jid):return dict(cancel_requested=True,upstream_cancel_confirmed=False)


def run(client):return TranslationRun(PrefixSource(map(envelope,rows())),client,dict(provider='fixture',model='fixture'),first=0,last=2,unit_fixture=True)


class RuntimeTests(unittest.TestCase):
    def test_prompt_contract_sync(self):
        self.assertEqual(json.loads(Path('translator/output-contract.json').read_text(encoding='utf-8')),RULES)
    def test_single_repair_same_packet_different_id(self):
        c=FixtureClient(1);r=run(c);r.scheduler.resume();self.assertTrue(r.tick())
        self.assertEqual(len(c.calls),2);self.assertEqual(c.calls[0]['packet'],c.calls[1]['packet']);self.assertNotEqual(c.calls[0]['job_id'],c.calls[1]['job_id'])
        self.assertEqual(r.scheduler.semantic_committed_seq,2);self.assertFalse(any(x['real_native_receipt'] for x in r.records))
        self.assertTrue(r.records[-1]['batch_diff']);self.assertTrue(r.records[-1]['boundary_markers'])
        self.assertEqual(set(r.records[-1]['display_previews']),{'quiet_guard','proactive_patrol'})
    def test_two_failed_rounds_stop_four_attempts(self):
        c=FixtureClient(99);r=run(c);r.scheduler.resume();r.tick();r.tick()
        self.assertEqual(len(c.calls),4);self.assertEqual(r.scheduler.state,'degraded_paused');self.assertEqual(r.scheduler.semantic_committed_seq,-1)
        self.assertFalse(r.tick())
    def test_pause_late_receipt_ignored(self):
        c=FixtureClient();r=run(c);c.on_invoke=lambda:r.scheduler.pause(True)
        r.scheduler.resume();self.assertFalse(r.tick());self.assertEqual(r.scheduler.semantic_committed_seq,-1)
    def test_resume_after_cancel_uses_new_attempt(self):
        c=FixtureClient();r=run(c);c.on_invoke=lambda:r.scheduler.pause(True)
        r.scheduler.resume();r.tick();first=c.calls[0]['job_id'];c.on_invoke=None;r.scheduler.resume();r.tick()
        self.assertNotEqual(first,c.calls[1]['job_id']);self.assertEqual(r.scheduler.semantic_committed_seq,2)
    def test_result_only_still_requires_coverage(self):
        e=Distiller()
        for raw in rows()[:2]:e.ingest(envelope(raw))
        from translator.packet import empty_tree
        t=empty_tree('fixture',-1);p,_=finalize_translator_packet(e,-1,bounded_tree=t)
        t,m,_=reduce_tree(t,{},p,proposal(p));e.ingest(envelope(rows()[2]));p,_=finalize_translator_packet(e,1,bounded_tree=t,semantic_memory=m)
        self.assertTrue(any(b['actions'] and b['call_count']==0 for b in p['delta_blocks']))
    def test_no_automatic_ruleout_on_switch(self):
        p,_=pack();from translator.packet import empty_tree
        t,m,_=reduce_tree(empty_tree('fixture',-1),{},p,proposal(p))
        e=Distiller()
        for raw in rows()+[call(3,'b'),result(4,'b')]:e.ingest(envelope(raw))
        p,_=finalize_translator_packet(e,2,bounded_tree=t)
        q=proposal(p);q['ops']=[dict(op='close_attempt',attempt_id='A01',status='switched',outcome_line='暂停旧方案改换思路',outcome_basis='native_tool_result',refs=sorted(p['tree']['allowed_evidence_refs'])),dict(op='annotate_uncertainty',target_node_id='A01',kind='missing_intent',note='新返回尚缺路线解释',covered_deltas=[b['delta_key'] for b in p['delta_blocks']],refs=sorted(p['tree']['allowed_evidence_refs']))]
        t,m,q=reduce_tree(t,m,p,q);self.assertEqual(len(m['prior_attempts']),1);self.assertEqual(m.get('ruled_out_attempts',[]),[])
    def test_review_escapes_and_does_not_fake_tree(self):
        p,_=pack();record=dict(packet=p,status='fallback_static')
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/'review.html';write_review(target,[record],Redactor(b'k'*32));text=target.read_text(encoding='utf-8')
            self.assertNotIn('innerHTML',text);self.assertIn('Content-Security-Policy',text);self.assertIn('没有生成模拟树',text)


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.client=FixtureClient();self.run=run(self.client);self.ui=Observer(self.run)
        self.thread=threading.Thread(target=self.ui.server.serve_forever,daemon=True);self.thread.start()
        self.base=self.ui.url.split('/#')[0]
    def tearDown(self):self.ui.server.shutdown();self.ui.server.server_close();self.thread.join(timeout=2)
    def get(self,path,body=None,token=True):
        req=Request(self.base+path,data=wire(body).encode('utf-8') if body else None,headers={'Authorization':'Bearer '+self.ui.token} if token else {})
        with urlopen(req,timeout=3) as r:return json.load(r)
    def test_default_paused_no_calls(self):
        state=self.get('/api/state');self.assertEqual(state['state'],'paused');self.assertEqual(self.client.calls,[])
    def test_unauthorized(self):
        with self.assertRaises(HTTPError) as e:self.get('/api/state',token=False)
        self.assertEqual(e.exception.code,403)
    def test_future_evidence_forbidden(self):
        with self.assertRaises(HTTPError) as e:self.get('/api/evidence?ref=E2:0')
        self.assertEqual(e.exception.code,409)
    def test_step_and_seek_clean_state(self):
        self.get('/api/action',dict(action='step'));self.run.tick();self.assertEqual(self.get('/api/state')['semantic_committed_seq'],2)
        self.get('/api/action',dict(action='seek',seq=0));s=self.get('/api/state');self.assertEqual(s['semantic_committed_seq'],-1);self.assertEqual(s['tree']['nodes'],[]);self.assertIsNone(s['notice'])
        self.assertEqual(s['static_visible_seq'],2);self.assertEqual(s['pending_events'],3)
        self.get('/api/action',dict(action='step'));self.assertTrue(self.run.tick());self.assertEqual(self.get('/api/state')['semantic_committed_seq'],2)
    def test_sensitivity_preview_switch_does_not_call_model(self):
        self.get('/api/action',dict(action='step'));self.run.tick()
        self.run.records[-1]['display_previews']={'quiet_guard':dict(visible=False),'proactive_patrol':dict(visible=True)}
        self.assertIsNone(self.get('/api/state')['notice']);calls=len(self.client.calls)
        self.get('/api/action',dict(action='sensitivity',value='proactive_patrol'))
        state=self.get('/api/state');self.assertIsNotNone(state['notice']);self.assertEqual(len(self.client.calls),calls);self.assertEqual(state['semantic_committed_seq'],2)


if __name__=='__main__':unittest.main()
