# coding: utf-8
import copy
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from translator.compiler import binding,compile_ir,CompileError
from translator.packet import empty_tree
from translator.protocol import template
from translator.reducer import reduce_tree
from test_distiller import event,call,result
from test_translator_v12 import pack
from test_translator_v13 import boot,rehash
from test_translator_runtime import FixtureClient,run


def reported():
    p,_=pack([event(0,'assistant/message',content='我正在复现脚本失败，先核对返回'),
              call(1,args=dict(command='python a.py')),result(2,text='HTTP 404\nEXIT=1')])
    v=boot();v['segments'][0].update(intent_basis='model_self_report',intent_supports=['G1.report'])
    return p,v


class PrimaryWitnessTests(unittest.TestCase):
    def test_tool_plus_report_retains_native_authority(self):
        p,v=reported();v['segments'][0]['outcome_supports']=['G2.tool','G1.report']
        q=compile_ir(p,v);t,_,_=reduce_tree(empty_tree('fixture',-1),{},p,q)
        self.assertEqual(t['nodes'][-1]['outcome_basis'],'native_tool_result')
        self.assertEqual(q['ops'][-1]['refs'],compile_ir(p,dict(v,segments=[dict(v['segments'][0],outcome_supports=['G2.tool'])]))['ops'][-1]['refs'])

    def test_context_order_does_not_change_primary_witness(self):
        p,v=reported();s=v['segments'][0];s['outcome_supports']=['G1.report','G2.tool']
        first=compile_ir(p,v);s['outcome_supports'].reverse();self.assertEqual(first,compile_ir(p,v))

    def test_report_only_still_cannot_prove_native_result(self):
        p,v=reported();v['segments'][0]['outcome_supports']=['G1.report']
        with self.assertRaises(CompileError) as caught:compile_ir(p,v)
        e=caught.exception;self.assertEqual((e.code,e.path),('outcome_authority','segments[0].outcome_supports'))
        for text in ('at least one .tool','received=["G1.report"]','primary_allowed=["G2.tool"]','allowed='):
            self.assertIn(text,str(e))

    def test_empty_tool_supports_still_rejected(self):
        p,v=reported();v['segments'][0]['outcome_supports']=[]
        with self.assertRaisesRegex(CompileError,'outcome_authority'):compile_ir(p,v)

    def test_empty_self_report_intent_still_rejected(self):
        p,v=reported();v['segments'][0]['intent_supports']=[]
        with self.assertRaisesRegex(CompileError,'intent_authority'):compile_ir(p,v)

    def test_self_report_intent_can_include_real_tool_context(self):
        p,v=reported();v['segments'][0]['intent_supports']=['G2.tool','G1.report']
        q=compile_ir(p,v);self.assertEqual(q['ops'][-1]['intent_basis'],'model_self_report')

    def test_tool_only_is_not_a_model_self_report(self):
        p,v=reported();v['segments'][0]['intent_supports']=['G2.tool']
        with self.assertRaisesRegex(CompileError,'intent_authority'):compile_ir(p,v)

    def test_self_report_outcome_can_include_tool_context_without_upgrade(self):
        p,v=reported();v['segments'][0].update(outcome_basis='model_self_report',outcome_supports=['G1.report','G2.tool'])
        self.assertEqual(compile_ir(p,v)['ops'][-1]['outcome_basis'],'model_self_report')

    def test_empty_self_report_outcome_still_rejected(self):
        p,v=reported();v['segments'][0].update(outcome_basis='model_self_report',outcome_supports=[])
        with self.assertRaisesRegex(CompileError,'outcome_authority'):compile_ir(p,v)

    def test_user_instruction_cannot_be_a_model_outcome(self):
        p,_=pack();v=boot();v['segments'][0].update(outcome_basis='model_self_report',outcome_supports=['G1.report','G2.tool'])
        with self.assertRaisesRegex(CompileError,'outcome_authority'):compile_ir(p,v)

    def test_user_instruction_cannot_be_a_model_intent(self):
        p,_=pack();v=boot();v['segments'][0].update(intent_basis='model_self_report',intent_supports=['G1.report','G2.tool'])
        with self.assertRaisesRegex(CompileError,'intent_authority'):compile_ir(p,v)

    def test_diff_accepts_tool_context_but_not_tool_in_place_of_diff(self):
        p,v=reported();p['delta_blocks'][1]['changes']=[dict(source_refs=binding(p)['mapping']['supports']['G2.tool'])];rehash(p)
        v['segments'][0].update(outcome_basis='native_diff',outcome_supports=['G2.tool','G2.diff','G1.report'])
        self.assertEqual(compile_ir(p,v)['ops'][-1]['outcome_basis'],'native_diff')
        v['segments'][0]['outcome_supports']=['G2.tool','G1.report']
        with self.assertRaisesRegex(CompileError,'at least one .diff'):compile_ir(p,v)

    def test_tool_accepts_diff_context(self):
        p,v=reported();p['delta_blocks'][1]['changes']=[dict(source_refs=binding(p)['mapping']['supports']['G2.tool'])];rehash(p)
        v['segments'][0]['outcome_supports']=['G2.diff','G2.tool']
        self.assertEqual(compile_ir(p,v)['ops'][-1]['outcome_basis'],'native_tool_result')

    def test_matched_verification_not_invented_from_successful_execution(self):
        p,v=reported();v['segments'][0].update(outcome_basis='matched_verification',outcome_supports=['G2.tool'])
        with self.assertRaisesRegex(CompileError,'at least one .verify'):compile_ir(p,v)
        v['segments'][0]['outcome_supports']=['G2.verify','G2.tool']
        with self.assertRaisesRegex(CompileError,'missing_support'):compile_ir(p,v)

    def test_nonexistent_context_not_ignored_when_primary_is_valid(self):
        p,v=reported();v['segments'][0]['outcome_supports']=['G2.tool','G2.diff']
        with self.assertRaises(CompileError) as caught:compile_ir(p,v)
        self.assertEqual(caught.exception.code,'missing_support');self.assertIn('allowed=',str(caught.exception))

    def test_cross_group_context_not_ignored_when_primary_is_valid(self):
        p,v=reported();s=v['segments'][0];s.update(groups=['G2'],intent_basis='observed_only',intent_supports=['G2.tool'],outcome_supports=['G2.tool','G1.report'])
        with self.assertRaisesRegex(CompileError,'support_scope'):compile_ir(p,v)

    def test_unknown_stays_unknown_even_with_empirical_context(self):
        p,v=reported();v['segments'][0].update(outcome_basis='unknown',outcome_supports=['G2.tool','G1.report'])
        self.assertEqual(compile_ir(p,v)['ops'][-1]['outcome_basis'],'unknown')

    def test_mixed_supports_do_not_override_completion_conflict(self):
        p,v=reported();v['segments'][0].update(status='completed',outcome_supports=['G2.tool','G1.report'])
        with self.assertRaisesRegex(CompileError,'completion_conflicts'):compile_ir(p,v)

    def test_observed_intent_without_support_still_rejected(self):
        p,v=reported();v['segments'][0].update(intent_basis='observed_only',intent_supports=[])
        with self.assertRaisesRegex(CompileError,'intent_authority'):compile_ir(p,v)

    def test_new_positive_and_negative_examples_executable(self):
        examples=json.loads(Path('translator/few-shots-v132.json').read_text(encoding='utf-8'))
        self.assertEqual(len(examples),6)
        for example in examples[3:]:
            p,_=reported();value=example['output'];q=compile_ir(p,value)
            reduce_tree(empty_tree('fixture',-1),{},p,q)
            negative=example['counterexample'];bad=copy.deepcopy(value)
            bad['segments'][0][negative['path'].split('.')[-1]]=negative['value']
            with self.assertRaises(CompileError) as caught:compile_ir(p,bad)
            self.assertEqual(caught.exception.code,negative['expected_error'])

    def test_new_templates_pin_revision_and_preserve_old_prompt(self):
        self.assertEqual(template('declarative')['revision'],'translator-v1.3.2')
        self.assertEqual(template('declarative',True)['compiler_revision'],'compiler-v1.3.2')
        self.assertEqual(hashlib.sha256(Path('translator/system-prompt-v13.txt').read_bytes()).hexdigest(),'4862500914ec7942f9c5a34e3063203fc28e334c6f77129a1055a83267ef4541')
        self.assertEqual(hashlib.sha256(Path('translator/few-shots-v13.json').read_bytes()).hexdigest(),'525f9d4e70a7a5a0379cc707e2f9fa35cde568061978e9849350a604c8f0dac3')


class RepairFeedbackTests(unittest.TestCase):
    def test_same_request_next_round_keeps_feedback_but_same_fuse_limit(self):
        c=FixtureClient(99);r=run(c);r.scheduler.resume();r.tick();r.tick()
        self.assertNotIn('repair_context',c.calls[0]);self.assertIn('repair_context',c.calls[2])
        self.assertEqual(c.calls[2]['repair_context'],r.records[1]['repair_diagnostic'])
        self.assertEqual(len(c.calls),4);self.assertEqual(r.scheduler.state,'degraded_paused')
        self.assertEqual(len(r.repair_feedback),1)

    def test_replay_generation_does_not_reuse_feedback(self):
        c=FixtureClient(99);r=run(c);r.scheduler.resume();r.tick()
        r.scheduler.seek(-1,preserve_observed=True);r.scheduler.resume();r.tick()
        self.assertNotIn('repair_context',c.calls[2])

    def test_route_change_does_not_reuse_feedback(self):
        c=FixtureClient(99);r=run(c);r.scheduler.resume();r.tick()
        r.scheduler.route_binding_id='new-route';r.tick()
        self.assertNotIn('repair_context',c.calls[2])

    def test_source_epoch_does_not_reuse_feedback(self):
        c=FixtureClient(99);r=run(c);r.scheduler.resume();r.tick()
        r.scheduler.source_epoch+=1;r.tick();self.assertNotIn('repair_context',c.calls[2])

    def test_success_clears_request_feedback(self):
        c=FixtureClient(2);r=run(c);r.scheduler.resume();r.tick();self.assertTrue(r.tick())
        self.assertEqual(r.repair_feedback,{})

    def test_diagnostic_redacted_and_limited_in_utf8_bytes(self):
        c=FixtureClient();r=run(c);r.scheduler.resume()
        with patch('translator.runner.validate',side_effect=ValueError('token=PRIVATE_SECRET_SENTINEL_123 '+('汉'*3000))):r.tick()
        text=c.calls[1]['repair_context']
        self.assertNotIn('PRIVATE_SECRET_SENTINEL',text);self.assertLessEqual(len(text.encode('utf-8')),2048)
        self.assertEqual(text,r.records[0]['repair_diagnostic'])


if __name__=='__main__':unittest.main()
