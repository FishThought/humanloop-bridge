import json,shutil,subprocess,unittest
from pathlib import Path
from tests.step35_fixture import Fixture
from delivery_matrix import project_delivery


class PluginVerificationPayloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('node'):raise unittest.SkipTest('node unavailable')
        p=subprocess.run(['node',str(Path(__file__).with_name('test_tool_result_summary.mjs')),'--payloads'],capture_output=True,encoding='utf-8',timeout=15)
        if p.returncode:raise AssertionError(p.stdout+p.stderr)
        cls.payloads=json.loads(p.stdout)

    def setUp(self):
        self.f=Fixture();self.f.confirm([self.f.item('evidence_check')])
    def tearDown(self):self.f.close()
    def check_case(self,name,expected):
        rt=self.f.rt
        rt.verification.prepare(self.f.tid,self.f.body(expected_contract_version=1,criterion_id='c1',recipe_id='unittest_summary_v1'))
        self.assertTrue(self.f.pre()['allow'])
        before=(self.f.ws/'a.py').read_bytes()
        self.f.post(response=self.payloads[name])
        r=rt.verification.list(self.f.tid)['receipts'][0]
        self.assertEqual(r['execution_result']['passed'],expected,r)
        self.assertEqual(r['supports_criterion'],expected,r)
        matrix=project_delivery(rt,self.f.tid)
        self.assertEqual(matrix['criteria'][0]['status']=='verified',expected,matrix)
        self.assertEqual(before,(self.f.ws/'a.py').read_bytes())
        self.assertEqual(rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
        return r

    def test_camel_content_payload_verifies(self):self.check_case('normal',True)
    def test_snake_output_payload_verifies(self):self.check_case('snake',True)
    def test_long_untruncated_verbose_tail_verifies(self):self.check_case('long',True)
    def test_omitted_middle_failure_cannot_verify(self):
        r=self.check_case('failed_middle',False)
        self.assertTrue(r['execution_result']['failure_markers_observed'])
    def test_truncated_ok_tail_not_full_proof(self):self.check_case('truncated_ok',False)
    def test_upstream_truncation_not_overwritten(self):self.check_case('upstream_truncated',False)
    def test_boolean_is_not_exit_zero(self):self.check_case('bool_exit',False)
    def test_nonzero_exit_not_verified(self):self.check_case('failed_exit',False)
    def test_failure_cannot_be_overridden_by_ok_tail(self):self.check_case('failed_full',False)
    def test_seventh_content_item_not_dropped(self):self.check_case('content7error',False)
    def test_native_error_flag_not_ignored(self):self.check_case('errorflag',False)
    def test_conflicting_exit_aliases_not_accepted(self):self.check_case('ambiguous_code',False)


if __name__=='__main__':unittest.main()
