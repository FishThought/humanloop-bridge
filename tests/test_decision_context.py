import copy
import hashlib
import json
import os
import time
import unittest
from unittest.mock import patch
from tests.step35_fixture import Fixture


class DecisionContextTests(unittest.TestCase):
    def setUp(self):self.f=Fixture();self.rt=self.f.rt;self.d=self.rt.decisions
    def tearDown(self):self.f.close()
    def prepare(self,text='先核对现状，再改缓存',**kw):return self.d.prepare(self.f.tid,self.f.body(guidance=text,**kw))['context']
    def test_live_fallback_six_sections_no_fabricated_anchor_or_side_effect(self):
        before={p.relative_to(self.f.ws).as_posix():p.read_bytes() for p in self.f.ws.rglob('*') if p.is_file()}
        with patch.object(self.f.store,'put_blob',side_effect=AssertionError('no workspace snapshot blobs')):c=self.prepare()
        h=c['model_input']['history'];self.assertEqual(h['mode'],'live_context_without_semantic_anchor');self.assertIsNone(h['anchor']);self.assertEqual(len(h['sections']),6)
        self.assertEqual(before,{p.relative_to(self.f.ws).as_posix():p.read_bytes() for p in self.f.ws.rglob('*') if p.is_file()})
        self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
        self.assertEqual(self.f.store.planning.get(self.f.tid)['phase'],'running')
    def test_same_input_stable_id_changed_guidance_new_id(self):
        a=self.prepare();b=self.prepare();self.assertEqual(a['context_id'],b['context_id'])
        self.assertNotEqual(a['context_id'],self.prepare('另一条指导')['context_id'])
    def test_content_change_even_preserved_metadata_stales(self):
        c=self.prepare();p=self.f.ws/'a.py';st=p.stat();p.write_text('x=2\n');os.utime(str(p),ns=(st.st_atime_ns,st.st_mtime_ns))
        self.assertFalse(self.d.status(self.f.tid,c['context_id'])['current'])
    def test_contract_and_plan_and_gate_fence_stale(self):
        c=self.prepare();self.f.confirm([self.f.item()]);self.assertIn('changed',self.d.status(self.f.tid,c['context_id'])['reason'])
        c=self.prepare();self.rt.controls.apply(self.f.tid,self.f.body(action='pause'));self.assertFalse(self.d.status(self.f.tid,c['context_id'])['current'])
    def test_expiry_and_task_isolation(self):
        c=self.prepare()
        with patch('decision_context.time.time',return_value=c['expires_at']+1):self.assertFalse(self.d.status(self.f.tid,c['context_id'])['current'])
        with self.assertRaisesRegex(ValueError,'context_unknown'):self.d.load('other',c['context_id'])
    def test_scope_limits_and_no_arbitrary_paths_or_messages(self):
        for i in range(40):(self.f.ws/('f%d.py'%i)).write_text('x=1')
        c=self.prepare();self.assertEqual(len(c['model_input']['workspace']['artifact_versions']),32)
        self.assertEqual(c['model_input']['workspace']['scope']['completeness'],'partial_declared_scope')
        with self.assertRaisesRegex(ValueError,'unknown_fields'):self.d.prepare(self.f.tid,self.f.body(guidance='test',workspace_dir='C:/'))
    def test_guidance_redacted_and_oversize_never_dispatched(self):
        c=self.prepare('token=superprivatecredential')
        self.assertNotIn('superprivatecredential',json.dumps(c))
        with self.assertRaisesRegex(ValueError,'guidance_required'):self.prepare('x'*8001)
        self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM assistant_jobs').fetchone()['n'],0)
    def test_model_result_cannot_approve_or_invent_refs(self):
        c=self.prepare();j=dict(context_id=c['context_id'],input=c['model_input'])
        out=dict(context_id=c['context_id'],simulation_kind='advisory_preview',predictions=[],assumptions=[],uncovered=[dict(text='尚无具体证据',evidence_refs=[],uncertainty='未检查代码')])
        result=self.d.validate_output(j,out);self.assertFalse(result['creates_delivery']);self.assertEqual(result['authority'],'prediction_not_execution_evidence')
        for bad in [dict(out,verified=True),dict(out,uncovered=[dict(out['uncovered'][0],evidence_refs=['invented'])]),dict(out,simulation_kind='execution')]:
            with self.assertRaises(ValueError):self.d.validate_output(j,bad)
    def test_proposed_paths_are_not_file_read_capabilities(self):
        c=self.prepare();j=dict(context_id=c['context_id'],input=c['model_input'])
        prediction=dict(step=1,action='可能新增缓存模块',paths=['cache_new.py'],contract_effect='unknown',evidence_refs=[],uncertainty='实现方式未确定')
        out=dict(context_id=c['context_id'],simulation_kind='advisory_preview',predictions=[prediction],assumptions=[],uncovered=[dict(text='未运行测试',evidence_refs=[],uncertainty='预测而已')])
        self.d.validate_output(j,out)
        for path in ('../secret','C:/secret','/etc/passwd','\\root'):
            bad=copy.deepcopy(out);bad['predictions'][0]['paths']=[path]
            with self.assertRaisesRegex(ValueError,'unsafe_proposed_path'):self.d.validate_output(j,bad)
        self.assertFalse((self.f.ws/'cache_new.py').exists())
    def test_unknown_anchor_does_not_silently_use_live(self):
        with self.assertRaisesRegex(ValueError,'reader_unavailable'):self.prepare(anchor_selection={'source_id':'unknown','anchor_id':'a'})
    def test_context_survives_restart_without_future_file_backfill(self):
        from store import BridgeStore
        c=self.prepare();other=BridgeStore(self.f.store.data_dir)
        self.assertEqual(other.tasks.decisions.load(self.f.tid,c['context_id'])['model_input'],c['model_input'])
        (self.f.ws/'a.py').write_text('new version')
        self.assertFalse(other.tasks.decisions.status(self.f.tid,c['context_id'])['current'])
        self.assertEqual(other.tasks.decisions.load(self.f.tid,c['context_id'])['model_input'],c['model_input'])
    def test_large_tree_export_stays_bounded_with_explicit_omissions(self):
        for i in range(150):(self.f.ws/('module_%03d.py'%i)).write_text('x=1')
        c=self.prepare();w=c['model_input']['workspace']
        self.assertLessEqual(len(w['entries']),96);self.assertGreater(w['scope']['model_tree_entries_omitted'],0)
        self.assertLessEqual(len(json.dumps(c['model_input'],ensure_ascii=False).encode('utf-8')),32768)
    def test_malformed_anchor_values_are_named_errors(self):
        for value in ([],None,{}):
            with self.assertRaisesRegex(ValueError,'anchor_selection_invalid'):
                self.prepare(anchor_selection={'source_id':value,'anchor_id':'a'})

if __name__=='__main__':unittest.main()
