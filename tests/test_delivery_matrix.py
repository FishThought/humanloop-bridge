import unittest
from tests.step35_fixture import Fixture
from delivery_matrix import project_delivery


class MatrixTests(unittest.TestCase):
    def setUp(self):self.f=Fixture()
    def tearDown(self):self.f.close()
    def test_no_criteria_and_no_fake_green(self):
        r=project_delivery(self.f.rt,self.f.tid);self.assertIsNone(r['total_count']);self.assertEqual(r['criteria_status'],'unconfirmed')
    def test_verified_then_stale(self):
        f=self.f;f.confirm([f.item('evidence_check')])
        f.rt.verification.prepare(f.tid,f.body(expected_contract_version=1,criterion_id='c1',recipe_id='unittest_summary_v1'))
        f.pre();f.post();r=project_delivery(f.rt,f.tid);self.assertEqual(r['criteria'][0]['status'],'verified')
        (f.ws/'a.py').write_text('changed')
        r=project_delivery(f.rt,f.tid);self.assertEqual(r['criteria'][0]['status'],'stale');self.assertFalse(r['changes_task_state'])
    def test_unobserved_is_not_assessed_not_false_accusation(self):
        self.f.confirm([self.f.item()]);r=project_delivery(self.f.rt,self.f.tid)
        self.assertEqual(r['criteria'][0]['status'],'not_assessed');self.assertEqual(r['model_calls'],0)

if __name__=='__main__':unittest.main()
