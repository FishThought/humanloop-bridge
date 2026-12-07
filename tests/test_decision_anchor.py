import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_translator_continuation_brief as reader_fixture
from tests.step35_fixture import Fixture
from trusted_readers import TrustedReaders


class AnchoredDecisionTests(unittest.TestCase):
    def setUp(self):
        self.f=Fixture();self.r=reader_fixture.BriefContractTests();self.r.setUp()
        self.readers=TrustedReaders(self.f.store)
        self.readers.register('reader',self.r.store.path,parent_task_id=self.f.tid,parent_workspace=str(self.f.ws))
        self.f.rt.decisions.readers=self.readers
    def tearDown(self):self.r.tearDown();self.f.close()
    def test_exact_anchor_and_current_disk_are_separate_no_reader_writes(self):
        before=self.r.store.path.read_bytes()
        c=self.f.rt.decisions.prepare(self.f.tid,self.f.body(guidance='先核对再行动',anchor_selection={'source_id':'reader','anchor_id':self.r.anchor['anchor_id']}))['context']
        h=c['model_input']['history'];self.assertEqual(h['anchor']['snapshot_seq'],self.r.anchor['snapshot_seq'])
        self.assertEqual(h['anchor']['node_id'],self.r.anchor['node_id']);self.assertEqual(h['mode'],'anchored_history_plus_current_observations')
        self.assertEqual(len(h['sections']),6);self.assertIn('a.py',c['model_input']['workspace']['artifact_versions'])
        self.assertEqual(before,self.r.store.path.read_bytes());self.assertTrue(self.f.rt.decisions.status(self.f.tid,c['context_id'])['current'])
        self.assertEqual(self.f.rt.decisions.sources(self.f.tid)['sources'][0]['source_id'],'reader')
    def test_unbound_source_not_offered_or_accepted(self):
        self.readers.sources['reader']['parent_task_id']='different-task'
        self.assertEqual(self.f.rt.decisions.sources(self.f.tid)['sources'],[])
        with self.assertRaisesRegex(ValueError,'not_bound_to_task'):
            self.f.rt.decisions.prepare(self.f.tid,self.f.body(guidance='x',anchor_selection={'source_id':'reader','anchor_id':self.r.anchor['anchor_id']}))

if __name__=='__main__':unittest.main()
