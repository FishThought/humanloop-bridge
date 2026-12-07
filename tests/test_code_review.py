import copy,json,unittest
from unittest.mock import patch
from tests.step35_fixture import Fixture
from code_review import local_patrol,make_hunks
from contracts import wire


class CodeReviewTests(unittest.TestCase):
    def setUp(self):self.f=Fixture();self.s=self.f.rt.reviews
    def tearDown(self):self.f.close()
    def prepare(self,purpose='diff_review',**kw):
        return self.s.prepare(self.f.tid,self.f.body(purpose=purpose,paths=['a.py'],**kw))['context']
    def architecture(self,**kw):
        lines={k:dict(applicability='not_applicable',text='本任务无此状态，原因已核对') for k in ('state','reuse','failure')}
        return self.s.save_architecture(self.f.tid,self.f.body(plan_revision=1,expected_attachment_revision=0,lines=lines,**kw))
    def test_optional_architecture_keeps_approval_and_is_revision_bound(self):
        before=self.f.store.planning.get(self.f.tid)['approved_revision'];r=self.architecture()
        self.assertFalse(r['changes_plan_approval']);self.assertEqual(self.f.store.planning.get(self.f.tid)['approved_revision'],before)
        self.assertEqual(self.f.store.planning.context(self.f.tid)['architecture_card']['attachment_revision'],1)
        with self.assertRaisesRegex(ValueError,'attachment_conflict'):self.architecture()
    def test_not_applicable_requires_reason_and_no_client_authority(self):
        b=self.f.body(plan_revision=1,expected_attachment_revision=0,lines={k:dict(applicability='not_applicable',text='') for k in ('state','reuse','failure')})
        with self.assertRaisesRegex(ValueError,'reason_required'):self.s.save_architecture(self.f.tid,b)
        with self.assertRaisesRegex(ValueError,'unknown_fields'):self.s.save_architecture(self.f.tid,dict(b,approved=True))
    def test_real_hunks_versions_and_zero_workspace_writes(self):
        (self.f.ws/'a.py').write_text('x=2\n');before=(self.f.ws/'a.py').read_bytes()
        with patch.object(self.f.store,'put_blob',side_effect=AssertionError('no blobs on read')):c=self.prepare()
        h=c['report']['hunks'][0];self.assertNotEqual(h['old_sha256'],h['new_sha256']);self.assertEqual(h['path'],'a.py')
        self.assertEqual(h['lines'][0]['old'],1);self.assertEqual(c['model_input']['review_kind'],'advisory_review')
        self.assertEqual(before,(self.f.ws/'a.py').read_bytes());self.assertEqual(self.f.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
    def test_scope_rejects_arbitrary_path_and_caps(self):
        with self.assertRaisesRegex(ValueError,'trusted_catalog'):self.s.prepare(self.f.tid,self.f.body(purpose='diff_review',paths=['../secret']))
        self.assertIn('a.py',self.s.catalog(self.f.tid)['paths'])
    def test_file_or_architecture_change_stales_context(self):
        (self.f.ws/'a.py').write_text('x=2\n');c=self.prepare();self.architecture()
        self.assertFalse(self.s.status(self.f.tid,c['context_id'])['current'])
        c=self.prepare();(self.f.ws/'a.py').write_text('x=3\n');self.assertFalse(self.s.status(self.f.tid,c['context_id'])['current'])
    def test_context_corruption_rejected(self):
        c=self.prepare();value=self.s.load(self.f.tid,c['context_id']);value['purpose']='delivery_review'
        with self.f.rt.tx():self.f.rt.db.execute('UPDATE code_review_contexts SET data=? WHERE id=?',(wire(value),c['context_id']))
        with self.assertRaisesRegex(ValueError,'integrity_error'):self.s.load(self.f.tid,c['context_id'])
    def test_static_patrol_only_added_lines_is_not_proof(self):
        code='import requests\ndef work(cache=[]):\n    return requests.get("https://fixture.invalid")\n'
        (self.f.ws/'a.py').write_text(code);c=self.prepare();findings=c['report']['local_findings']
        self.assertTrue(any(f['kind']=='timeout_not_visible' for f in findings));self.assertTrue(any(f['kind']=='shared_mutable_default' for f in findings))
        self.assertTrue(all(f['status']=='review_candidate_not_confirmed_bug' for f in findings))
        h=make_hunks('a.py',code,code+'x=3\n','old','new');self.assertEqual(local_patrol('a.py',code+'x=3\n',h)[0],[])
    def test_binary_or_missing_baseline_not_synthetic_success(self):
        (self.f.ws/'a.py').write_bytes(b'\0binary');c=self.prepare();self.assertEqual(c['report']['hunks'],[])
        self.assertIn('not_reviewed',c['report']['files'][0]['status'])
    def test_strict_hunk_line_and_verification_authority(self):
        (self.f.ws/'a.py').write_text('x=2\n');c=self.prepare();h=c['model_input']['diff']['hunks'][0]
        j=dict(purpose='diff_review',context_id=c['context_id'],input=c['model_input'])
        out=dict(context_id=c['context_id'],review_kind='advisory_review',summary='需人工核对',findings=[],limitations=['未执行测试'],navigation=[],reviewed_hunk_ids=[])
        self.assertEqual(self.s.validate_output(j,out)['unreviewed_hunk_ids'],[h['hunk_id']])
        f=dict(hunk_id=h['hunk_id'],side='new',line=999,kind='other',observation='观察',hypothesis='假设',recommendation='核对',evidence_refs=[])
        with self.assertRaisesRegex(ValueError,'invalid_hunk_or_line'):self.s.validate_output(j,dict(out,findings=[f],reviewed_hunk_ids=[h['hunk_id']]))
        with self.assertRaisesRegex(ValueError,'fields_or_binding'):self.s.validate_output(j,dict(out,verified=True))
    def test_delivery_review_cannot_invent_criteria_or_green(self):
        c=self.prepare('delivery_review');j=dict(purpose='delivery_review',context_id=c['context_id'],input=c['model_input'])
        out=dict(context_id=c['context_id'],review_kind='advisory_review',summary='未设标准，仅建议补证',findings=[],limitations=['无法判定全任务完成'])
        self.assertFalse(self.s.validate_output(j,out)['changes_verification'])
        with self.assertRaisesRegex(ValueError,'invalid_subject'):
            self.s.validate_output(j,dict(out,findings=[dict(subject_kind='criterion',subject_id='invented',assessment='needs_evidence',explanation='gap',evidence_refs=[])]))
    def test_hunk_selection_is_bound_not_client_code(self):
        (self.f.ws/'a.py').write_text('x=2\n');c=self.prepare();ident=c['report']['hunks'][0]['hunk_id']
        selected=self.s.prepare(self.f.tid,self.f.body(purpose='diff_review',paths=['a.py'],hunk_ids=[]))['context']
        self.assertEqual(selected['model_input']['diff']['hunks'],[]);self.assertEqual(selected['model_input']['diff']['omitted_model_hunks'],1)
        with self.assertRaisesRegex(ValueError,'invalid_hunk_selection'):
            self.s.prepare(self.f.tid,self.f.body(purpose='diff_review',paths=['a.py'],hunk_ids=['invented']))
    def test_deleted_file_has_old_version_lines_not_new_file_fiction(self):
        (self.f.ws/'a.py').unlink();c=self.prepare();h=c['report']['hunks'][0]
        self.assertIsNone(h['new_sha256']);self.assertTrue(h['old_sha256']);self.assertTrue(all(x['new'] is None for x in h['lines']))

    def test_deleted_test_assertions_are_must_review(self):
        for old in ('assert value == 1\n','self.assertEqual(value, 1)\n'):
            h=make_hunks('tests/test_a.py',old,'pass\n','old','new')[0]
            self.assertEqual(h['priority'],'must_review')
        ordinary=make_hunks('tests/test_a.py','x=1\n','x=2\n','old','new')[0]
        self.assertEqual(ordinary['priority'],'foldable')

    def test_dependency_and_permission_config_are_must_review(self):
        for path in ('package.json','requirements.txt','requirements-dev.txt','pyproject.toml','config/permissions.json','.github/workflows/security.yml','config/rbac.yaml'):
            with self.subTest(path=path):
                self.assertEqual(make_hunks(path,'a=1\n','a=2\n','old','new')[0]['priority'],'must_review')
        self.assertEqual(make_hunks('config/display.json','a=1\n','a=2\n','old','new')[0]['priority'],'suggested_review')

if __name__=='__main__':unittest.main()
