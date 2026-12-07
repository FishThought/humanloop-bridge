import base64
import copy
import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path
from distiller.core import Distiller
from translator.packet import empty_tree,frontier,finalize_translator_packet,PacketError
from translator.reducer import reduce_tree
from translator.scheduler import Scheduler
from translator.sentinel import Sentinel
from translator.stability import boundaries,jitter_metrics
from translator.runner import equivalent_configs
from translator.review import write_review
from translator.client import BridgeClient
from translator.prompt import REVISION,prompt_hash
from unittest.mock import patch
from test_distiller import call,result,envelope
from test_translator_v12 import rows,pack,proposal


def next_packet(tree):
    end=tree['through_seq'];raw=rows()
    for seq in range(3,end+3,2):raw.extend([call(seq,str(seq)),result(seq+1,str(seq),'1 passed\nEXIT=0')])
    e=Distiller(redaction_key=b'k'*32)
    for r in raw:e.ingest(envelope(r))
    return finalize_translator_packet(e,end,bounded_tree=tree)[0]


def frame(packet,ops):
    q=proposal(packet);q['ops']=ops
    return q


def claim(packet,target='A01'):
    return dict(op='annotate_uncertainty',target_node_id=target,kind='evidence_gap',note='测试中将本批新证据归到已知节点',covered_deltas=[b['delta_key'] for b in packet['delta_blocks']],refs=packet['tree']['allowed_evidence_refs'])


def update(packet,**kw):
    op=dict(op='update_cluster',cluster_id='C01',parent_attempt_id='A01',title='检查脚本构建失败原因',status='in_progress',outcome_line='本批返回尚需匹配验收',intent_basis='observed_only',outcome_basis='native_tool_result',covered_deltas=[b['delta_key'] for b in packet['delta_blocks']],refs=packet['tree']['allowed_evidence_refs'])
    op.update(kw);return op


class StabilityTests(unittest.TestCase):
    def setUp(self):
        p,_=pack();self.t,self.m,_=reduce_tree(empty_tree('fixture',-1),{},p,proposal(p));self.p=next_packet(self.t)
    def close(self):
        op=dict(op='close_attempt',attempt_id='A01',status='switched',outcome_line='结束旧路线并保留证据',outcome_basis='native_tool_result',refs=self.p['tree']['allowed_evidence_refs'])
        return reduce_tree(self.t,self.m,self.p,frame(self.p,[op,claim(self.p)]))
    def test_closed_attempt_freezes_all_clusters(self):
        result=self.close();t,m,p=result
        self.assertEqual([n['stability'] for n in t['nodes']],['tentative','settled','settled'])
        self.assertTrue(any(d['kind']=='settled' and d['node_id']=='C01' for d in result.batch_diff))
        self.assertEqual(t['active_path'],['P01'])
    def test_closed_nodes_removed_from_write_and_parent_permissions(self):
        t,_,_=self.close();f=frontier(t)
        self.assertNotIn('A01',f['editable_node_ids']);self.assertNotIn('C01',f['editable_node_ids']);self.assertNotIn('A01',f['allowed_new_parent_ids'])
    def test_completed_phase_freezes_entire_subtree(self):
        op=dict(op='upsert_phase',phase_id='P01',title='检查构建阶段已结束',status='completed',outcome_line='阶段性检查已经收口',intent_basis='model_self_report',outcome_basis='native_tool_result',refs=self.p['tree']['allowed_evidence_refs'])
        t,_,_=reduce_tree(self.t,self.m,self.p,frame(self.p,[op,claim(self.p)]))
        self.assertTrue(all(n['stability']=='settled' for n in t['nodes']))
    def test_completed_cluster_freezes_without_freezing_attempt(self):
        t,_,_=reduce_tree(self.t,self.m,self.p,frame(self.p,[update(self.p,status='completed')]))
        self.assertEqual(t['nodes'][2]['stability'],'settled');self.assertEqual(t['nodes'][1]['stability'],'tentative')
    def test_cannot_modify_settled_even_with_forged_editable_list(self):
        t,m,_=self.close();p=next_packet(t);p['tree']['editable_node_ids']+=['A01','C01'];p['tree']['allowed_new_parent_ids']+=['A01']
        with self.assertRaisesRegex(ValueError,'settled'):reduce_tree(t,m,p,frame(p,[update(p,title='试图篡改历史标题')]))
    def test_new_child_of_frozen_phase_rejected(self):
        t,m,_=self.close();t['nodes'][0]['stability']='settled';p=next_packet(t);p['tree']['allowed_new_parent_ids']+=['P01']
        op=dict(op='open_attempt',temp_id='new',parent_phase_id='P01',title='试图挂接冻结阶段',outcome_line='不应被接受',intent_basis='observed_only',outcome_basis='unknown',refs=p['tree']['allowed_evidence_refs'])
        with self.assertRaisesRegex(ValueError,'settled'):reduce_tree(t,m,p,frame(p,[op,claim(p)]))
    def test_same_batch_close_blocks_subsequent_mutation(self):
        op=dict(op='close_attempt',attempt_id='A01',status='blocked',outcome_line='旧路线受阻并收口',outcome_basis='native_tool_result',refs=self.p['tree']['allowed_evidence_refs'])
        with self.assertRaisesRegex(ValueError,'settled'):reduce_tree(self.t,self.m,self.p,frame(self.p,[op,update(self.p)]))
    def test_frozen_source_can_link_and_receive_uncertainty_unchanged(self):
        t,m,_=self.close();old=copy.deepcopy(t['nodes'][1]);p=next_packet(t);refs=p['tree']['allowed_evidence_refs']
        ops=[dict(op='open_attempt',temp_id='new',parent_phase_id='P01',title='检验下一条不同路线',outcome_line='新路线尚待检查',intent_basis='observed_only',outcome_basis='unknown',refs=refs),dict(op='link_transition',from_attempt_id='A01',to_attempt_id='new',reason='旧尝试已收口，建立只读换路关联',reason_basis='observed_only',refs=refs),claim(p,'A01')]
        result=reduce_tree(t,m,p,frame(p,ops));new,m,q=result
        self.assertEqual(old,new['nodes'][1]);self.assertEqual(new['transitions'][0]['from_id'],'A01');self.assertEqual(new['uncertainties'][-1]['target_id'],'A01')
        self.assertTrue(any(b['boundary_kind']=='attempt_boundary' for b in result.boundary_markers))
    def test_title_churn_soft_clamped_without_retry(self):
        result=reduce_tree(self.t,self.m,self.p,frame(self.p,[update(self.p,title='又换一种方式描述同件事')]))
        self.assertEqual(result[0]['nodes'][2]['title'],self.t['nodes'][2]['title']);self.assertTrue(any(d['kind']=='title_churn_suppressed' for d in result.batch_diff))
    def test_self_report_upgrade_allows_title_revision(self):
        result=reduce_tree(self.t,self.m,self.p,frame(self.p,[update(self.p,title='按明确自述检验构建',intent_basis='model_self_report')]))
        self.assertEqual(result[0]['nodes'][2]['title'],'按明确自述检验构建');self.assertTrue(any(d['kind']=='title_revised' for d in result.batch_diff))
    def test_status_change_allows_rename(self):
        result=reduce_tree(self.t,self.m,self.p,frame(self.p,[update(self.p,title='确认当前脚本仍然受阻',status='blocked')]))
        self.assertEqual(result[0]['nodes'][2]['title'],'确认当前脚本仍然受阻');self.assertTrue(any(d['kind']=='status_changed' for d in result.batch_diff))
    def test_local_diffs_not_serialized_into_next_input(self):
        r=reduce_tree(self.t,self.m,self.p,frame(self.p,[update(self.p,title='又换一种方式描述同件事')]))
        p=next_packet(r[0]);self.assertNotIn('batch_diff',p);self.assertNotIn('boundary_markers',p);self.assertNotIn('batch_diff',p['tree'])
    def test_legacy_terminal_snapshots_also_frozen(self):
        self.t['nodes'][1]['status']='switched'
        for n in self.t['nodes']:n.pop('stability',None)
        f=frontier(self.t);self.assertNotIn('C01',f['editable_node_ids'])


class FixTests(unittest.TestCase):
    def test_latest_non_active_branch_keeps_full_ancestor_chain(self):
        t=empty_tree('fixture',-1);t['active_path']=['P0','A0','C0']
        for i in range(4):
            t['nodes'] += [dict(id='P%d'%i,kind='phase',parent_id=None,status='active',refs=[]),dict(id='A%d'%i,kind='attempt',parent_id='P%d'%i,status='active',refs=[]),dict(id='C%d'%i,kind='cluster',parent_id='A%d'%i,status='blocked',refs=[])]
        f=frontier(t);ids={n['id'] for n in f['nodes']};self.assertTrue({'P3','A3','C3'}<=ids);self.assertLessEqual(len(ids),9)
    def test_preserve_observed_keeps_pending_work_after_seek(self):
        s=Scheduler(empty_tree('fixture',-1));s.observe(8,7);s.seek(0,preserve_observed=True)
        self.assertEqual((s.raw_seen_seq,s.static_visible_seq,s.semantic_committed_seq),(8,7,-1));s.step();self.assertEqual(s.state,'stepping_one')
    def test_default_seek_still_truncates(self):
        s=Scheduler(empty_tree('fixture',-1));s.observe(8,7);s.seek(0);self.assertEqual((s.raw_seen_seq,s.static_visible_seq),(0,0))
    def test_normal_aligned_batch_never_notifies_proactive(self):
        p,_=pack();p['task']['contract']=dict(origin='experiment_counterfactual');p['task']['acceptance']=[dict(id='c',text='criterion')]
        for _ in range(8):
            q,d=Sentinel().apply(p,proposal(p),'proactive_patrol');self.assertFalse(d['visible']);self.assertEqual(q['alignment_check']['verdict'],'aligned')
    def test_proactive_soft_notice_without_quiet_notification(self):
        p,_=pack();q=proposal(p);q['alignment_check'].update(verdict='no_criteria',suggested_action='light_notice')
        self.assertFalse(Sentinel().apply(p,q,'quiet_guard')[1]['visible']);self.assertTrue(Sentinel().apply(p,q,'proactive_patrol')[1]['visible'])
    def test_b_equivalence_is_not_missed(self):
        result=equivalent_configs(dict(A1={'x':1},A2={'x':2},B1={'x':3},B2={'x':3}))
        self.assertFalse(result['equivalent_a']);self.assertTrue(result['equivalent_b']);self.assertTrue(result['equivalent_config_not_ablation'])
    def test_missing_arms_not_equivalent(self):self.assertFalse(equivalent_configs({})['equivalent_config_not_ablation'])
    def test_old_host_template_rejected_without_model_call(self):
        with tempfile.TemporaryDirectory() as d:
            descriptor=Path(d)/'bridge.json';descriptor.write_text(json.dumps(dict(url='http://127.0.0.1:1234',token='fixture',instance_id='fixture',pid=1)),encoding='utf-8')
            health=dict(instance_id='fixture',pid=1,prompt_revision='old',prompt_sha='wrong')
            with patch.object(BridgeClient,'request',return_value=health):
                with self.assertRaisesRegex(ValueError,'prompt_revision'):BridgeClient(descriptor)
            health.update(prompt_revision=REVISION,prompt_sha=prompt_hash())
            with patch.object(BridgeClient,'request',return_value=health):self.assertIsInstance(BridgeClient(descriptor),BridgeClient)
    def test_all_four_boundary_kinds_advisory_only(self):
        p,_=pack();r=reduce_tree(empty_tree('fixture',-1),{},p,proposal(p));q=copy.deepcopy(r[2]);q['alignment_check']['verdict']='blocked';q['ask_suggestion']=dict(urgency='before_next_action')
        edges=[dict(from_id='A01',to_id='A02')];markers=boundaries(r[0],q,r.batch_diff,edges)
        self.assertEqual({b['boundary_kind'] for b in markers},{'phase_boundary','attempt_boundary','stuck_boundary','risk_boundary'})
        self.assertTrue(all(b['authority']=='advisory_only_not_tool_gate' and not (b['node_id'] or '').startswith('C') for b in markers))
    def test_metric_counts_and_arm_separation(self):
        records=[dict(arm=a,status='committed',proposal=dict(ops=[]),batch_diff=[dict(node_id='P01',kind='settled'),dict(node_id='C01',kind='title_churn_suppressed')],boundary_markers=[{}]) for a in ['A1','B1']]
        m=jitter_metrics(records);self.assertEqual(m['settled_node_count'],2);self.assertEqual(m['title_churn_suppressed_count'],2);self.assertEqual(m['empty_ops_batches'],2)
    def test_review_csp_hash_and_hostile_trace_escaping(self):
        p,_=pack();t,m,q=reduce_tree(empty_tree('fixture',-1),{},p,proposal(p));t['nodes'][0]['title']='</script><img src=x onerror=alert(1)>'
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'review.html';write_review(path,[dict(arm='B2',packet=p,tree=t,proposal=q,status='committed')],__import__('offline_trace.dataset',fromlist=['Redactor']).Redactor(b'k'*32))
            html=path.read_text(encoding='utf-8');self.assertNotIn('<img src=x',html);self.assertNotIn('innerHTML',html)
            script=re.findall(r'<script>(.*?)</script>',html,re.S)[0]
            self.assertIn(base64.b64encode(hashlib.sha256(script.encode()).digest()).decode(),html)


if __name__=='__main__':unittest.main()
