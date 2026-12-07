import unittest
from unittest.mock import patch
from tests.step35_fixture import Fixture
from contracts import wire


class ReceiptTests(unittest.TestCase):
    def setUp(self):self.f=Fixture();self.rt=self.f.rt;self.f.confirm([self.f.item('evidence_check')])
    def tearDown(self):self.f.close()
    def prepare(self):return self.rt.verification.prepare(self.f.tid,self.f.body(expected_contract_version=1,criterion_id='c1',recipe_id='unittest_summary_v1'))
    def receipt(self):return self.rt.verification.list(self.f.tid)['receipts'][0]
    def test_exact_pre_post_versions_and_duplicate(self):
        self.prepare();self.assertTrue(self.f.pre()['allow']);self.f.post();self.f.post()
        r=self.receipt();self.assertTrue(r['supports_criterion']);self.assertEqual(r['validity'],'valid')
        self.assertEqual(len(self.rt.verification.list(self.f.tid)['receipts']),1)
    def test_post_only_does_not_invent_proof(self):
        self.f.pre();self.f.post();self.assertEqual(self.rt.verification.list(self.f.tid)['receipts'],[])
    def test_exit_zero_without_summary_is_insufficient(self):
        self.prepare();self.f.pre();self.f.post(response={'exit_code':0,'output':'completed'})
        self.assertFalse(self.receipt()['supports_criterion'])
    def test_changed_file_during_and_after_test(self):
        self.prepare();self.f.pre();(self.f.ws/'a.py').write_text('x=2');self.f.post()
        self.assertFalse(self.receipt()['supports_criterion'])
        (self.f.ws/'a.py').write_text('x=3');self.assertEqual(self.receipt()['validity'],'stale')
    def test_no_arbitrary_command_or_scope(self):
        with self.assertRaisesRegex(ValueError,'unknown_fields'):
            self.rt.verification.prepare(self.f.tid,self.f.body(criterion_id='c1',recipe_id='unittest_summary_v1',command='whoami'))
        self.prepare();self.f.pre(args={'command':'python -m unittest'})
        self.f.post();self.assertEqual(self.rt.verification.list(self.f.tid)['receipts'],[])
    def test_read_does_not_write_blob_snapshot(self):
        self.prepare();self.f.pre();self.f.post()
        with patch.object(self.f.store,'put_blob',side_effect=AssertionError('GET must not write blobs')):
            self.assertEqual(self.receipt()['validity'],'valid')
    def test_unknown_shell_after_valid_receipt_is_unknown(self):
        self.prepare();self.f.pre();self.f.post();self.f.pre('later',args={'command':'unknown mutation'})
        self.f.post('later');self.assertEqual(self.receipt()['validity'],'unknown')
    def test_overlapping_calls_do_not_prove_exclusive_scope(self):
        self.f.pre('other','read',{'path':'a.py'});self.prepare();self.f.pre();self.f.post()
        self.assertFalse(self.receipt()['supports_criterion'])
    def test_post_only_observation_never_proves_tested_version(self):
        result=self.rt.verification.observe(self.f.tid,self.f.body(expected_contract_version=1,criterion_id='c1'))
        self.assertEqual(result['receipt']['kind'],'artifact_observation')
        self.assertFalse(result['receipt']['supports_criterion']);self.assertFalse(result['proves_tested_version'])
    def test_structured_write_stales_even_if_restored_bytes(self):
        self.prepare();self.f.pre();self.f.post()
        self.f.pre('w','write',{'path':'a.py'})
        self.f.post('w')
        self.assertEqual(self.receipt()['validity'],'stale')

if __name__=='__main__':unittest.main()
