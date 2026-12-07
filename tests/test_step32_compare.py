import json,unittest
from pathlib import Path
import test_step32_branch_build as fixture
from branch_compare import compare
from task_runtime import encode


class BranchCompareTests(unittest.TestCase):
    def setUp(self):self.f=fixture.BranchBuildTests();self.f.setUp()
    def tearDown(self):self.f.tearDown()
    def branches(self):
        return self.f.service.create(self.f.body('left')),self.f.service.create(self.f.body('right'))
    def test_four_lanes_same_premise_and_unknown_usage_not_zero(self):
        a,b=self.branches();value=compare(self.f.service,a['task_id'],b['task_id'])
        self.assertTrue(value['premise']['comparable']);self.assertFalse(value['automatic_ranking']);self.assertEqual(value['model_calls'],0)
        self.assertIsNone(value['costs']['left']['assistant']['tokens']['input_tokens'])
        self.assertIsNone(value['dead_ends_and_errors']['ruled_out']['left_only'])
    def test_restore_level_difference_is_not_ranked(self):
        self.f.l2();a=self.f.service.create(self.f.body('left'));b=self.f.service.create(self.f.body('right',mode='L2_workspace_restorable'))
        value=compare(self.f.service,a['task_id'],b['task_id'])
        self.assertFalse(value['premise']['comparable']);self.assertIn('restore_level',value['premise']['differences'])
    def test_native_structured_file_observation_not_verified(self):
        a,b=self.branches();rt=self.f.b.rt;t=rt.task(a['task_id'])
        row=dict(tool_name='write',tool_input=dict(path=str(Path(a['workspace_dir'])/'a.py')),done=True,result=dict(is_error=False),pre=dict(allow=True))
        rt.db.execute('INSERT INTO calls VALUES (?,?,?,?,?,?)',('fixture-call',t['host_key'],t['task_id'],None,0,encode(row)))
        value=compare(self.f.service,a['task_id'],b['task_id']);file=value['changes']['files'][0]
        self.assertEqual(file['path'],'a.py');self.assertEqual(file['presence'],'left_only');self.assertEqual(file['left']['state'],'observed_only')
    def test_manifest_tampering_cannot_be_labeled_same_premise(self):
        a,b=self.branches();Path(a['manifest_path']).write_text('{}')
        value=compare(self.f.service,a['task_id'],b['task_id']);self.assertFalse(value['premise']['comparable']);self.assertIn('manifest_integrity',value['premise']['differences'])
    def test_non_branch_task_not_silently_compared(self):
        from trusted_readers import BranchConflict
        with self.assertRaises(BranchConflict):compare(self.f.service,self.f.b.tid,self.f.b.tid)

if __name__=='__main__':unittest.main()
