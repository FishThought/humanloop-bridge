import copy,json,unittest
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from pathlib import Path
from tests.step4_fixture import LocalReader,report_for
from tests.step35_fixture import Fixture
from translator.reader import ReaderAPI
from translator.observer import READER_BUILD
from server import BridgeServer


class Step4ReaderHTTPTests(unittest.TestCase):
    def setUp(self):
        self.r=LocalReader();self.f=Fixture();self.bound=report_for(self.f,self.r)
        cfg=dict(source=dict(snapshot_db_path=str(self.r.store.path),parent_task_id=self.f.tid,native_binding=self.bound['origin'],scope_id=self.r.values[-1]['scope_id']))
        self.server=BridgeServer(port=0,data_dir=self.f.store.data_dir,auth_enabled=True,auth_token='fixture-step4-private',reader_sources=cfg)
        self.server.app.readers.bind_verification('source',self.r.values[-1]['snapshot_id'],self.bound['origin']['run_id'],self.bound['mapped_sequences'])
        self.server.start_background()
    def tearDown(self):self.server.close();self.f.close();self.r.close()
    def get(self,path,auth=True):
        req=Request(self.server.base_url+path,headers={'Authorization':'Bearer fixture-step4-private'} if auth else {})
        try:
            with urlopen(req,timeout=10) as response:
                data=response.read();content=response.headers.get('Content-Type','')
                return response.status,json.loads(data) if 'json' in content else data.decode('utf-8')
        except HTTPError as e:return e.code,e.read().decode('utf-8')
    def test_registered_readonly_link_works_for_closed_task(self):
        code,data=self.get('/api/tasks/'+self.f.tid+'/reader-links');self.assertEqual(code,200,data)
        link=data['links'][0];self.assertEqual(link['url'],'/reader?source=source');self.assertTrue(link['available'])
        self.assertEqual(link['study_eligibility']['learning_mode'],'eligible_verified')
        self.assertNotIn('fixture-step4-private',json.dumps(data));self.assertNotIn(str(self.r.store.path),json.dumps(data))
        code,html=self.get(link['url'],False);self.assertEqual(code,200);self.assertIn('step4-familiarity',html)
    def test_main_reader_asof_never_borrows_later_report(self):
        old=self.r.values[0]['snapshot_id'];new=self.r.values[-1]['snapshot_id']
        a=self.get('/api/readers/source/step4/view?id='+old)[1];b=self.get('/api/readers/source/step4/view?id='+new)[1]
        self.assertFalse(a['study_eligibility']['quiz_allowed']);self.assertTrue(b['study_eligibility']['quiz_allowed'])
        self.assertEqual(a['display_snapshot_id'],old);self.assertEqual(b['display_snapshot_id'],new)
    def test_auth_source_and_generation_guards(self):
        self.assertEqual(self.get('/api/readers/source/step4/view',False)[0],401)
        self.assertGreaterEqual(self.get('/api/readers/not-registered/step4/view')[0],400)
        bad=copy.deepcopy(self.bound['mapped_sequences']);bad['bad']='file:///x'
        with self.assertRaisesRegex(ValueError,'mapping'):
            self.server.app.readers.bind_verification('source',self.r.values[-1]['snapshot_id'],self.bound['origin']['run_id'],bad)
    def test_registered_reads_do_not_write_source_or_invoke_models(self):
        before=self.r.store.db.total_changes
        for route in ('state','snapshot','tree','step4/view','dashboard','usage','anchors','metrics'):
            code,data=self.get('/api/readers/source/'+route);self.assertEqual(code,200,(route,data))
        self.assertEqual(self.r.store.db.total_changes,before)
        self.assertEqual(self.f.rt.db.execute('SELECT COUNT(*) n FROM assistant_jobs').fetchone()['n'],0)
        self.assertEqual(self.f.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
    def test_standalone_reader_uses_same_4a_and_evidence_guide(self):
        api=ReaderAPI(self.r.run);sid=self.r.values[-1]['snapshot_id']
        data=api.get('/api/reader/step4/view?id='+sid);self.assertEqual(data['extra_model_calls'],0)
        self.assertFalse(data['study_eligibility']['quiz_allowed'])
        original=api.get('/api/reader/evidence?id='+sid+'&ref=E4:0')
        self.assertIn('guide',original);self.assertIn('自述',original['guide']['text'])
        self.assertEqual(self.r.run.scheduler.semantic_committed_seq,12)
    def test_raw_tape_not_guessed_for_registered_snapshot_only_source(self):
        code,data=self.get('/api/readers/source/evidence?ref=E4:0')
        self.assertGreaterEqual(code,400);self.assertIn('evidence_source_unavailable',str(data))
    def test_learning_jobs_and_arbitrary_paths_not_enabled(self):
        self.assertEqual(self.f.rt.assistant.PURPOSES,('contract_draft','guidance_preview','delivery_review','diff_review'))
        source=self.server.app.readers.sources['source']
        self.assertNotIn('token',source)
        asset=self.get('/reader-assets/step4.js',False);self.assertEqual(asset[0],200)
        self.assertNotIn('assistant/jobs',asset[1]);self.assertNotIn('innerHTML',asset[1])


if __name__=='__main__':unittest.main()
