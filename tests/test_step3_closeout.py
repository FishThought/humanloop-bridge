import copy,json,unittest
from urllib.request import Request,urlopen
from urllib.error import HTTPError
import test_step31_control as runtime_fixture
from server import BridgeServer
from translator.brief_budget import budget_brief,validate_brief
import test_translator_continuation_brief as brief_fixture


class LegacyGuards(unittest.TestCase):
    def setUp(self):
        self.f=runtime_fixture.ControlTests();self.f.setUp()
        self.server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.f.s.data_dir,auth_enabled=False);self.server.start_background()
    def tearDown(self):self.server.close();self.f.tearDown()
    def post(self,path,body):
        try:
            with urlopen(Request(self.server.base_url+path,data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})) as response:return response.status,json.load(response)
        except HTTPError as e:return e.code,json.load(e)
    def test_old_checkpoint_decide_rejected(self):
        status,value=self.post('/api/sessions/'+self.f.tid+'/checkpoints/C01/decide',dict(action='continue'))
        self.assertEqual(status,400);self.assertIn('workflow_decision',value['error'])
    def test_old_mode_rejected_even_with_run_epoch(self):
        b=self.f.body('pause');b['mode']='off'
        status,value=self.post('/api/sessions/'+self.f.tid+'/mode',b)
        self.assertEqual(status,400);self.assertIn('legacy_mode_disabled',value['error'])
    def test_store_mode_cannot_clear_task_pause(self):
        self.f.apply('pause')
        with self.assertRaisesRegex(ValueError,'mode_off_forbidden'):self.f.s.update_mode(self.f.tid,mode='off')
        self.assertEqual(self.f.c.state(self.f.tid)['gate'],'gate_blocked')
        self.assertTrue(self.f.s.get_session(self.f.tid)['breakpoint']['manual_pause_requested'])
    def test_workflow_approval_preserves_gate_requires_continue(self):
        f=self.f;f.apply('pause')
        cid=f.s.planning.checkpoint(f.tid,1,[dict(step_id='S1',status='in_progress',summary='test')],['S1'],title='test',problem='test',plan='test')
        card=f.s.planning.decide(f.tid,cid,1,'continue','approve-paused')
        self.assertTrue(card['decision']['requires_explicit_continue'])
        self.assertEqual(f.c.state(f.tid)['gate'],'gate_blocked')
        self.assertEqual(f.s.get_session(f.tid)['breakpoint']['status'],'must_checkpoint')
        f.apply('continue');self.assertEqual(f.c.state(f.tid)['gate'],'running')
        self.assertEqual(f.s.get_session(f.tid)['breakpoint']['status'],'running')


class TopKTests(unittest.TestCase):
    def setUp(self):self.f=brief_fixture.BriefContractTests();self.f.setUp()
    def tearDown(self):self.f.tearDown()
    def test_current_issue_survives_and_budget_used(self):
        f=self.f;f.facts['unresolved_issues']=[dict(id=str(i),seq=0,diagnostic='old'+str(i)+'x'*160,source_refs=['E0:0'],http=[403],occurrences=1) for i in range(80)]
        f.facts['unresolved_issues'].append(dict(id='active',seq=2,diagnostic='CURRENT_BLOCKER',source_refs=list(f.snap['tree']['nodes'][-1]['refs']),http=[401],occurrences=1))
        result=f.brief(max_characters=5000)
        self.assertIn('CURRENT_BLOCKER',result['preview']);self.assertLessEqual(result['budget']['characters'],5000)
        self.assertGreater(result['budget']['characters'],3000)
        self.assertEqual(sum(len(v) for v in result['overflow_records'].values()),81)
        validate_brief(result,result['brief_digest'])
    def test_irrelevant_long_item_does_not_starve_short_later_item(self):
        f=self.f;f.facts['unresolved_issues']=[dict(id='long',seq=2,diagnostic='HUGE'*10000,source_refs=['E2:0'],http=[],occurrences=1),
            dict(id='short',seq=1,diagnostic='SHORT_RETAIN',source_refs=['E1:0'],http=[],occurrences=1)]
        result=f.brief(max_characters=5000)
        self.assertIn('SHORT_RETAIN',result['preview']);self.assertNotIn('HUGE'*10,result['preview'])
        self.assertEqual(result['budget']['status'],'compacted_with_index')
    def test_required_content_is_not_removed_for_watermark(self):
        f=self.f;f.snap['task']['effective_goal']=dict(text='MANDATORY'*1000)
        f.facts['unresolved_issues']*=100
        result=f.brief(max_characters=3000)
        self.assertEqual(result['budget']['status'],'mandatory_content_exceeds_budget')
        self.assertIn('MANDATORY'*1000,result['preview'])

if __name__=='__main__':unittest.main()
