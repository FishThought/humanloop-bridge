import copy
import json
import subprocess
import unittest
from pathlib import Path
from distiller.signals import digest,wire
from translator.compiler import binding,model_view,compile_ir,CompileError,OpBudgetExceeded,smaller_prefix,validate_ir
from translator.packet import empty_tree
from translator.protocol import template
from translator.reducer import reduce_tree
from translator.runner import TranslationRun
from translator.prefix import PrefixSource
from translator.sentinel import Sentinel
from test_distiller import call,result,envelope
from test_translator_v12 import pack,rows,proposal

EXAMPLES=json.loads(Path('translator/few-shots-v13.json').read_text(encoding='utf-8'))


def rehash(p):
    p['identity'].pop('request_hash',None);p['identity']['request_hash']=digest(p);return p


def boot():return copy.deepcopy(EXAMPLES[0]['output'])


def next_fixture():
    p,_=pack();t,m,_=reduce_tree(empty_tree('fixture',-1),{},p,compile_ir(p,boot()))
    raw=rows()+[call(3,'b',args=dict(command='python a.py')),result(4,'b',text='Traceback: next failure\nEXIT=1')]
    p,_=pack(raw,after=2,bounded_tree=t,semantic_memory=m)
    return p,t,m


class CompilerTests(unittest.TestCase):
    def test_bootstrap_and_purity(self):
        p,_=pack();before=copy.deepcopy(p);q=compile_ir(p,boot());self.assertEqual(p,before)
        self.assertEqual(q,compile_ir(p,boot()));self.assertEqual(len(q['ops']),3)
        t,m,_=reduce_tree(empty_tree('fixture',-1),{},p,q);self.assertEqual(len(t['nodes']),3)
        self.assertEqual(q['alignment_check']['verdict'],'no_criteria');self.assertIsNone(q['ask_suggestion'])
    def test_three_executable_few_shots(self):
        for i in (1,2):
            p,t,m=next_fixture();q=compile_ir(p,EXAMPLES[i]['output']);new,mem,_=reduce_tree(t,m,p,q)
            self.assertEqual(new['through_seq'],4)
            self.assertEqual(len(q['ops']),1 if i==1 else 5)
            self.assertFalse(mem.get('ruled_out_attempts'))
    def test_few_shot_counterexamples_stay_executable(self):
        for i,example in enumerate(EXAMPLES):
            p=pack()[0] if i==0 else next_fixture()[0];v=copy.deepcopy(example['output']);negative=example['counterexample']
            field=negative['path'].split('.')[-1]
            if negative['value'] is None:v['segments'][0].pop(field)
            else:v['segments'][0][field]=negative['value']
            with self.assertRaises(CompileError) as e:compile_ir(p,v)
            self.assertEqual(e.exception.code,negative['expected_error'])
    def test_support_category_budget(self):
        p,_=pack();b=binding(p)
        for g in b['groups']:
            self.assertLessEqual(len([h for h in b['mapping']['supports'] if h.startswith(g+'.')]),4)
        self.assertNotIn('G2.verify',b['mapping']['supports'])
    def test_missing_support_exact_path(self):
        p,_=pack();v=boot();v['segments'][0]['outcome_supports']=['G2.diff']
        with self.assertRaisesRegex(CompileError,r'segments\[0\].outcome_supports: G2 has no diff'):compile_ir(p,v)
    def test_unknown_field_and_old_ops_rejected(self):
        p,_=pack();v=boot();v['ops']=[]
        with self.assertRaisesRegex(CompileError,'unknown_field'):compile_ir(p,v)
    def test_source_hash_cannot_drift(self):
        p,_=pack();p['delta_blocks'][0]['title']='tampered'
        with self.assertRaisesRegex(CompileError,'packet_hash'):compile_ir(p,boot())
    def test_generation_stale(self):
        p,_=pack();b=binding(p,generation=1)
        with self.assertRaisesRegex(CompileError,'stale_binding'):compile_ir(p,boot(),bound=b,generation=2)
    def test_foreign_mapping_rejected(self):
        p,_=pack();b=binding(p);b['mapping']['supports']['G1.diff']=['E0:0']
        with self.assertRaisesRegex(CompileError,'stale_binding'):compile_ir(p,boot(),bound=b)
    def test_duplicate_coverage(self):
        p,_=pack();v=boot();v['segments']*=2
        with self.assertRaisesRegex(CompileError,'duplicate_coverage'):compile_ir(p,v)
    def test_uncovered_group(self):
        p,_=pack();v=boot();v['segments'][0]['groups']=['G1'];v['segments'][0]['outcome_basis']='unknown';v['segments'][0]['outcome_supports']=[]
        with self.assertRaisesRegex(CompileError,'uncovered_group'):compile_ir(p,v)
    def test_support_must_belong_to_segment(self):
        p,_=pack();v=boot();v['segments'][0]['groups']=['G1']
        with self.assertRaisesRegex(CompileError,'support_scope'):compile_ir(p,v)
    def test_report_cannot_prove_native_result(self):
        p,_=pack();v=boot();v['segments'][0]['outcome_supports']=['G1.report']
        with self.assertRaisesRegex(CompileError,'outcome_authority'):compile_ir(p,v)
    def test_user_instruction_is_not_model_self_report(self):
        p,_=pack();v=boot();v['segments'][0]['intent_basis']='model_self_report'
        with self.assertRaisesRegex(CompileError,'intent_authority'):compile_ir(p,v)
    def test_no_contract_cannot_invent_alignment_or_ask(self):
        p,_=pack();v=boot();v['alignment']=dict(verdict='drifting',expected_vs_actual='自编用途边界',supports=['G2.tool'],criterion_ids=['invented'])
        with self.assertRaisesRegex(CompileError,'no_contract'):compile_ir(p,v)
        v=boot();v['ask_suggestion']=dict(question='invented')
        with self.assertRaisesRegex(CompileError,'unknown_field'):compile_ir(p,v)
    def test_switch_requires_reason(self):
        v=copy.deepcopy(EXAMPLES[2]['output']);del v['segments'][0]['switch_reason']
        with self.assertRaisesRegex(CompileError,'switch_reason'):validate_ir(v)
    def test_frozen_target_only_accepts_annotation(self):
        p,t,m=next_fixture();t['nodes'][-1]['stability']='settled';p['tree']['nodes'][-1]['stability']='settled';p['tree']['editable_node_ids'].remove('C01');rehash(p)
        v=copy.deepcopy(EXAMPLES[1]['output'])
        with self.assertRaisesRegex(CompileError,'read_only_target'):compile_ir(p,v)
        v['segments'][0].update(abstain=True,uncertainty=dict(kind='claim_evidence_conflict',note='晚到返回与旧结论不符'))
        q=compile_ir(p,v);new,_,_=reduce_tree(t,m,p,q)
        self.assertEqual(t['nodes'],new['nodes']);self.assertEqual(q['ops'][0]['op'],'annotate_uncertainty')
    def test_explicit_late_result_slot(self):
        p,t,m=next_fixture();v=copy.deepcopy(EXAMPLES[1]['output']);v['segments'][0]['target']='S3'
        q=compile_ir(p,v);self.assertEqual(q['ops'][0]['cluster_id'],'C01');reduce_tree(t,m,p,q)
    def test_completed_error_rejected_by_existing_reducer(self):
        p,_=pack();v=boot();v['segments'][0]['status']='completed'
        with self.assertRaisesRegex(ValueError,'conflicts'):reduce_tree(empty_tree('fixture',-1),{},p,compile_ir(p,v))
    def test_segment_cap(self):
        v=boot();v['segments']*=4
        with self.assertRaisesRegex(CompileError,'segment_budget'):validate_ir(v)
    def test_op_budget_and_strict_shrink(self):
        p,_=pack();original=p['delta_blocks'][1];p['delta_blocks']=[copy.deepcopy(original) for _ in range(3)]
        for i,g in enumerate(p['delta_blocks']):g['delta_key']['group_id']='fixture%d'%i
        rehash(p);v=boot();s=v['segments'][0];v['segments']=[]
        for i in range(1,4):v['segments'].append(dict(s,groups=['G%d'%i],intent_supports=['G%d.tool'%i],outcome_supports=['G%d.tool'%i]))
        with self.assertRaises(OpBudgetExceeded) as e:compile_ir(p,v)
        self.assertEqual(e.exception.count,9);cut=smaller_prefix(p);self.assertTrue(-1<cut<2)
    def test_one_group_five_op_bound(self):
        p,t,m=next_fixture();v=copy.deepcopy(EXAMPLES[2]['output']);self.assertEqual(len(compile_ir(p,v)['ops']),5)
    def test_switch_can_read_frozen_attempt_without_rewriting_it(self):
        p,t,m=next_fixture()
        for tree in (p['tree'],t):
            tree['nodes'][1]['status']='switched';tree['nodes'][1]['stability']='settled';tree['nodes'][2]['stability']='settled'
        p['tree']['editable_node_ids']=['P01'];p['tree']['allowed_new_parent_ids']=['ROOT','P01'];rehash(p)
        v=copy.deepcopy(EXAMPLES[2]['output']);v['segments'][0]['target']='S2'
        q=compile_ir(p,v);self.assertFalse(any(op['op']=='close_attempt' for op in q['ops']))
        new,_,_=reduce_tree(t,m,p,q);self.assertEqual(new['nodes'][1],t['nodes'][1]);self.assertTrue(new['transitions'])
    def test_previous_short_slot_compiles_in_order(self):
        p,_=pack();v=boot();first=v['segments'][0];first['groups']=['G1'];first['outcome_basis']='unknown';first['outcome_supports']=[]
        second=copy.deepcopy(EXAMPLES[1]['output']['segments'][0]);second.update(groups=['G2'],target='PREVIOUS',intent_supports=['G2.tool'],outcome_supports=['G2.tool'])
        v['segments'].append(second);q=compile_ir(p,v)
        self.assertEqual(q['ops'][-1]['cluster_id'],'_c0');self.assertEqual(len(q['ops']),4)
        reduce_tree(empty_tree('fixture',-1),{},p,q)
    def test_pending_action_cannot_borrow_another_groups_success(self):
        p,_=pack();p['delta_blocks'][1]['actions'][0].update(diagnostic_observed=False,execution=dict(state='pending_result'))
        rehash(p);v=boot();v['segments'][0]['status']='completed'
        with self.assertRaisesRegex(CompileError,'completion_conflicts'):compile_ir(p,v)
    def test_invalid_optional_empty_reason_is_not_silently_ignored(self):
        v=boot();v['empty_reason']=42
        with self.assertRaisesRegex(CompileError,'empty_reason'):validate_ir(v)
    def test_no_change_cannot_discard_work(self):
        p,_=pack();v=dict(now_caption='当前没有可更新的语义事实节点',segments=[],empty_reason='nothing')
        with self.assertRaisesRegex(CompileError,'uncovered_group'):compile_ir(p,v)
    def test_empty_boundary_can_no_change(self):
        p,_=pack();p['delta_blocks']=[];rehash(p)
        q=compile_ir(p,dict(now_caption='本批仅经过边界，没有新增可读事实',segments=[],empty_reason='boundary only'))
        self.assertEqual(q['ops'],[])
    def test_duplicate_json_key_rejected(self):
        with self.assertRaisesRegex(CompileError,'invalid_json'):validate_ir('{"segments":[],"segments":[]}')
    def test_no_criteria_repeated_distinct_failures_is_blocked(self):
        p,_=pack();q=compile_ir(p,boot());s=Sentinel()
        for i in (3,4,5):
            b=p['delta_blocks'][1];b['actions'][0]['source_refs']=['E%d:0'%i]
            out,_=s.apply(p,q)
        self.assertEqual(out['alignment_check']['verdict'],'blocked');self.assertIsNotNone(out['ask_suggestion'])
    def test_three_protocol_templates_and_old_prompt_equal(self):
        from translator.prompt import system_text,prompt_hash
        self.assertEqual(template()['system_text'],system_text());self.assertEqual(template()['sha256'],prompt_hash())
        self.assertNotEqual(template('declarative')['sha256'],template('declarative',True)['sha256'])
    def test_python_node_binding_and_model_view_parity(self):
        p,t,m=next_fixture();script="""import {createHash} from 'node:crypto';import {routingBinding,routingView} from './lib/translator-routing.js';let raw='';for await(const c of process.stdin)raw+=c;const p=JSON.parse(raw);const canon=v=>v===null||typeof v!=='object'?JSON.stringify(v):Array.isArray(v)?'['+v.map(canon).join(',')+']':'{'+Object.keys(v).sort().map(k=>JSON.stringify(k)+':'+canon(v[k])).join(',')+'}';const hash=v=>createHash('sha256').update(canon(v)).digest('hex');const b=routingBinding(p,hash);console.log(JSON.stringify({mapping:b.mapping,hash:b.mapping_hash,view:routingView(p,b)}));"""
        r=subprocess.run(['node','--input-type=module','-e',script],input=wire(p),stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf-8')
        self.assertEqual(r.returncode,0,r.stderr);out=json.loads(r.stdout);b=binding(p)
        self.assertEqual(out['hash'],b['mapping_hash']);self.assertEqual(out['mapping'],b['mapping']);self.assertEqual(out['view'],model_view(p,b))
    def test_declarative_runtime_goes_through_real_reducer(self):
        class Client:
            def invoke(self,body,on_job=None):
                self.body=body
                return dict(state='succeeded',result=dict(text=wire(boot()),receipt=dict(transport='unit_fixture',finish_kind='stop')))
        c=Client();r=TranslationRun(PrefixSource(map(envelope,rows())),c,dict(provider='fixture',model='fixture'),first=0,last=2,protocol='declarative',unit_fixture=True)
        r.scheduler.step();self.assertTrue(r.tick());self.assertEqual(r.scheduler.semantic_committed_seq,2)
        self.assertEqual(c.body['protocol'],'declarative');self.assertEqual(c.body['prompt_revision'],'translator-v1.3.2');self.assertIn('mapping_hash',c.body)
    def test_runtime_repack_does_not_spend_semantic_cursor_or_failure_budget(self):
        from unittest.mock import patch
        class Client:
            def __init__(self):self.calls=0
            def invoke(self,body,on_job=None):
                self.calls+=1
                return dict(state='succeeded',result=dict(text='{}',receipt=dict(transport='unit_fixture',finish_kind='stop')))
        c=Client();r=TranslationRun(PrefixSource(map(envelope,rows())),c,dict(provider='fixture',model='fixture'),first=0,last=2,protocol='declarative',unit_fixture=True)
        r.scheduler.step()
        with patch('translator.runner.compile_ir',side_effect=OpBudgetExceeded(9)):self.assertFalse(r.tick())
        self.assertEqual(c.calls,1);self.assertIsNone(r.scheduler.inflight);self.assertEqual(r.scheduler.semantic_committed_seq,-1)
        self.assertEqual(r.scheduler.failed_rounds,{});self.assertEqual(r.scheduler.state,'stepping_one')
        self.assertLess(r.records[0]['next_prefix_cut'],2)


if __name__=='__main__':unittest.main()
