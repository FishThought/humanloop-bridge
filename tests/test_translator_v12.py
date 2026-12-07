import copy
import json
import unittest
from distiller.core import Distiller
from distiller.signals import wire,digest
from distiller.packet import _refs
from translator.packet import finalize_translator_packet,empty_tree,frontier,PacketError
from translator.prefix import PrefixSource
from translator.scheduler import Scheduler,job_id
from translator.reducer import reduce_tree
from translator.sentinel import Sentinel
from translator.schema import validate
from test_distiller import event,call,result,envelope


def rows():return [event(0,'user/message',content='检查构建失败的具体原因'),call(1,args=dict(command='python a.py')),result(2,text='Traceback: failed\nEXIT=1')]
def pack(raw=None,after=-1,**kw):
    e=Distiller(redaction_key=b'k'*32)
    for r in raw or rows():e.ingest(envelope(r))
    t=kw.pop('bounded_tree',empty_tree('fixture',after))
    return finalize_translator_packet(e,after,bounded_tree=t,**kw)
def proposal(p):
    rr=sorted(_refs(p['delta_blocks']))
    base=dict(title='检查脚本构建失败原因',outcome_line='本批观察到构建尚未通过',intent_basis='observed_only',outcome_basis='native_tool_result',refs=rr)
    return dict(schema_version='humanloop.translator-output/v1',base_tree_version=p['identity']['base_tree_version'],request_hash=p['identity']['request_hash'],now_caption='正在检查脚本构建失败的具体原因',ops=[
        dict(op='upsert_phase',temp_id='p',status='active',**base),dict(op='open_attempt',temp_id='a',parent_phase_id='p',**base),
        dict(op='update_cluster',temp_id='c',parent_attempt_id='a',status='in_progress',covered_deltas=copy.deepcopy([b['delta_key'] for b in p['delta_blocks']]),**base)],
        alignment_check=dict(verdict='aligned',criteria_state=[],findings=[],criterion_refs=[],expected_vs_actual='本批排查构建失败，尚未证明修复',evidence_refs=rr,suggested_action='continue'),ask_suggestion=None)


class FinalizationTests(unittest.TestCase):
    def test_final_hash(self):
        p,b=pack();body=copy.deepcopy(p);h=body['identity'].pop('request_hash')
        self.assertEqual(h,digest(body));self.assertEqual(b['input_bytes'],len(wire(p).encode('utf-8')))
    def test_evidence_refs_compatibility(self):self.assertEqual(_refs(dict(evidence_refs=['E2:0'])),{'E2:0'})
    def test_contract_is_in_hash_and_redacted(self):
        c=dict(version=1,origin='experiment_counterfactual',confirmed_at=None,acceptance=[dict(id='q',text='csrftoken=SECRET_SENTINEL_LONG_123')],boundaries=[])
        p,_=pack(contract=c);self.assertNotIn('SECRET_SENTINEL',wire(p));self.assertEqual(p['task']['contract']['origin'],'experiment_counterfactual')
        self.assertNotEqual(pack()[0]['identity']['request_hash'],p['identity']['request_hash'])
    def test_memory_retained(self):
        p,_=pack(semantic_memory=dict(prior_attempts=[dict(id='A1',refs=['E0:0'])],ruled_out_attempts=[]))
        self.assertEqual(p['memory']['prior_attempts'][0]['id'],'A1')
    def test_missing_ref_rejected(self):
        with self.assertRaisesRegex(PacketError,'dangling'):pack(semantic_memory=dict(prior_attempts=[dict(refs=['E99:0'])]))
    def test_bad_ref_type_rejected(self):
        with self.assertRaisesRegex(PacketError,'invalid_ref'):pack(semantic_memory=dict(prior_attempts=[dict(refs='E0:0')]))
    def test_future_tree(self):
        with self.assertRaises(ValueError):pack(bounded_tree=empty_tree('fixture',0))
    def test_foreign_tree(self):
        with self.assertRaises(ValueError):pack(bounded_tree=empty_tree('other',-1))
    def test_latest_effective_goal_inherits_continue(self):
        p,_=pack([event(0,'user/message',content='检查构建失败的具体原因'),event(1,'user/message',content='继续')])
        self.assertEqual(p['task']['effective_goal']['source_refs'],['E0:0'])
    def test_delta_revision_key(self):
        p,_=pack();b=p['delta_blocks'][0];self.assertEqual(b['delta_key']['revision'],b['revision'])
    def test_prefix_contiguous(self):
        raw=[event(0,'user/message',content='检查构建')]
        for n in range(1,25,2):raw.extend([call(n,str(n),args=dict(command='python script%d.py'%n)),result(n+1,str(n),text='Traceback: err\n'+'x'*500+'\nEXIT=1')])
        src=PrefixSource(map(envelope,raw),redaction_key=b'k'*32);after=-1;intervals=[]
        while after<src.last:
            p,b=src.next_packet(after,src.last,bounded_tree=empty_tree('fixture',after),max_packet_bytes=6500,semantic_reserve=2000)
            self.assertLessEqual(b['input_bytes'],6500);self.assertEqual(p['identity']['after_seq'],after)
            after=p['identity']['through_seq'];intervals.append(after)
            self.assertTrue(all(c['observed_seq']<=after for c in p['carry']['evidence_catalog']))
        self.assertGreater(len(intervals),1);self.assertEqual(after,src.last)
    def test_indivisible(self):
        src=PrefixSource(map(envelope,rows()))
        with self.assertRaisesRegex(PacketError,'indivisible'):src.next_packet(-1,2,bounded_tree=empty_tree('fixture',-1),max_packet_bytes=1024,semantic_reserve=0)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.s=Scheduler(empty_tree('fixture',-1));self.s.observe(2,2);self.p=pack()[0]
    def commit(self,ticket):
        t,m,_=reduce_tree(self.s.tree,self.s.memory,self.p,proposal(self.p));return self.s.commit(ticket,t,m)
    def test_paused_no_dispatch(self):
        with self.assertRaises(ValueError):self.s.begin(self.p)
    def test_pause_finishes_only_inflight(self):
        self.s.resume();ticket=self.s.begin(self.p);self.s.pause();self.assertEqual(self.s.state,'pausing_after_inflight')
        self.s.observe(8,7);self.commit(ticket);self.assertEqual(self.s.semantic_committed_seq,2);self.assertEqual(self.s.pending_events,5);self.assertEqual(self.s.state,'paused')
    def test_single_step(self):
        self.s.step();self.commit(self.s.begin(self.p));self.assertEqual(self.s.state,'paused')
    def test_immediate_late_result(self):
        self.s.resume();ticket=self.s.begin(self.p);self.s.pause(True);self.assertFalse(self.commit(ticket));self.assertEqual(self.s.semantic_committed_seq,-1)
    def test_generation_discards(self):
        self.s.resume();ticket=self.s.begin(self.p);self.s.seek(0);self.assertFalse(self.commit(ticket));self.assertEqual(self.s.raw_seen_seq,0)
    def test_two_round_fuse_no_loss(self):
        self.s.resume()
        for _ in range(2):self.s.fail_round(self.s.begin(self.p))
        self.assertEqual(self.s.state,'degraded_paused');self.assertEqual(self.s.semantic_committed_seq,-1);self.assertEqual(self.s.pending_events,3)
    def test_one_inflight(self):
        self.s.resume();self.s.begin(self.p)
        with self.assertRaises(ValueError):self.s.begin(self.p)
    def test_no_future_after_seek(self):
        self.s.step();self.commit(self.s.begin(self.p));self.s.seek(0);self.assertEqual(self.s.tree['nodes'],[]);self.assertEqual(self.s.semantic_committed_seq,-1)
    def test_job_id_stable_attempt_specific(self):
        self.assertEqual(job_id(self.p,{},'v',0),job_id(self.p,{},'v',0));self.assertNotEqual(job_id(self.p,{},'v',0),job_id(self.p,{},'v',1))


class ReducerTests(unittest.TestCase):
    def setUp(self):self.p=pack()[0];self.t=empty_tree('fixture',-1);self.q=proposal(self.p)
    def test_three_levels_and_no_mutation(self):
        t,m,q=reduce_tree(self.t,{},self.p,self.q);self.assertEqual(t['active_path'],['P01','A01','C01']);self.assertEqual(self.t['nodes'],[])
    def test_unknown_field(self):
        self.q['ops'][0]['surprise']=1
        with self.assertRaises(ValueError):reduce_tree(self.t,{},self.p,self.q)
    def test_unknown_ref(self):
        self.q['ops'][0]['refs']=['E9999:0']
        with self.assertRaisesRegex(ValueError,'evidence'):reduce_tree(self.t,{},self.p,self.q)
    def test_stale(self):
        self.q['base_tree_version']=9
        with self.assertRaisesRegex(ValueError,'stale'):reduce_tree(self.t,{},self.p,self.q)
    def test_uncovered(self):
        self.q['ops'][2]['covered_deltas']=[]
        with self.assertRaisesRegex(ValueError,'uncovered'):reduce_tree(self.t,{},self.p,self.q)
    def test_wrong_revision(self):
        self.q['ops'][2]['covered_deltas'][0]['revision']+=1
        with self.assertRaisesRegex(ValueError,'delta_revision'):reduce_tree(self.t,{},self.p,self.q)
    def test_null_cluster(self):
        self.q['ops'][2].pop('temp_id');self.q['ops'][2]['cluster_id']=None
        with self.assertRaises(ValueError):validate(self.q)
    def test_temp_collision(self):
        self.q['ops'][1]['temp_id']='p'
        with self.assertRaisesRegex(ValueError,'duplicate_temp'):reduce_tree(self.t,{},self.p,self.q)
    def test_duplicate_json_key(self):
        with self.assertRaises(ValueError):validate('{"x":1,"x":2}')
    def test_error_cannot_green_cluster(self):
        self.q['ops'][2]['status']='completed'
        with self.assertRaisesRegex(ValueError,'conflicts'):reduce_tree(self.t,{},self.p,self.q)


class SentinelTests(unittest.TestCase):
    def test_no_criteria(self):
        p,_=pack();q,_=Sentinel().apply(p,proposal(p));self.assertEqual(q['alignment_check']['verdict'],'no_criteria')
    def test_no_criteria_does_not_hide_blocked(self):
        p,_=pack();q=proposal(p);q['alignment_check']['verdict']='blocked';q,_=Sentinel().apply(p,q);self.assertEqual(q['alignment_check']['verdict'],'blocked')
    def test_protected_native_diff(self):
        p,_=pack();p['task']['boundaries']=[dict(id='b',text='protected',protected_paths=['D:/task/a.py'],canonical_paths_confirmed=True)]
        p['delta_blocks'][0]['changes']=[dict(path='D:/task/a.py',source_refs=['E2:0'])]
        q,_=Sentinel().apply(p,proposal(p));self.assertEqual(q['alignment_check']['verdict'],'drifting')
    def test_ambiguous_path_is_not_violation(self):
        p,_=pack();p['task']['boundaries']=[dict(id='b',text='protected',protected_paths=['D:/task/a.py'])]
        p['delta_blocks'][0]['changes']=[dict(path='a.py',source_refs=['E2:0'])]
        q,_=Sentinel().apply(p,proposal(p));self.assertEqual(q['alignment_check']['findings'][0]['kind'],'indeterminate_boundary');self.assertNotEqual(q['alignment_check']['verdict'],'drifting')
    def test_old_error_not_counted_again(self):
        p,_=pack();s=Sentinel()
        for _ in range(4):q,_=s.apply(p,proposal(p))
        self.assertNotEqual(q['alignment_check']['verdict'],'blocked')
    def test_scoped_unverified_finish(self):
        p,_=pack();p['memory']['unverified_changes']=[dict(path='a.py',source_refs=['E2:0'])]
        p['delta_blocks'][0]['decision_cues']=[dict(spans=[dict(text='a.py 已完成全部修改')],source_refs=['E2:0'])]
        q,_=Sentinel().apply(p,proposal(p));self.assertEqual(q['alignment_check']['verdict'],'unverified_claim')


if __name__=='__main__':unittest.main()
