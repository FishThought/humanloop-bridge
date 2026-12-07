import copy,json,os,subprocess,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import test_translator_continuation_brief as fixture
from translator.brief_preview import compile_brief
from translator.brief_budget import content_digest,validate_brief,overflow_bytes,binding_digest
from translator.brief_overflow import publish_overflow
from translator.read_models import ReaderServices
from translator.snapshots import SnapshotStore
from translator.source_map import NativeSourceMap
from distiller.signals import digest


class BriefHardeningTests(unittest.TestCase):
    def setUp(self):self.f=fixture.BriefContractTests();self.f.setUp()
    def tearDown(self):self.f.tearDown()
    def test_l2_body_matches_resolver_and_no_model(self):
        import test_checkpoint_freeze as frozen
        from checkpoint_freeze import digest as frozen_digest
        f=self.f;c=frozen.CheckpointFreezeTests();c.setUp()
        try:
            cid=c.plan()['checkpoint_id'];context=c.report(cid)['context'];a=f.anchor;i=a['identity']
            b=dict(anchor_id=a['anchor_id'],snapshot_id=a['snapshot_id'],scope_id=a['scope_id'],
                dataset_id=i['dataset_id'],tree_run_id=i['tree_run_id'],replay_generation=i['replay_generation'],
                snapshot_seq=a['snapshot_seq'],parent_task_id=c.tid,checkpoint_id=cid,freeze_sha256=frozen_digest(context))
            value=compile_brief(a,f.snap,f.facts,checkpoint_binding=b,bridge_store=c.store)
            self.assertEqual(value['restoration']['restore_level'],'L2_workspace_restorable')
            self.assertEqual(value['sections'][5]['content']['restore_level'],value['restoration']['restore_level'])
            self.assertTrue(value['sections'][5]['content']['disk_snapshot_available'])
            self.assertFalse(value['restoration']['restore_verified'])
            self.assertNotIn('L1_context_only',value['prompt_body']['preview'].split('## 6.')[1])
            validate_brief(value,value['brief_digest'])
        finally:c.tearDown()
    def test_invalid_l2_binding_rejected(self):
        with self.assertRaisesRegex(ValueError,'trusted_checkpoint_store'):self.f.brief(checkpoint_binding={})
    def test_anchor_subtree_references_not_transition(self):
        f=self.f;tree=f.snap['tree'];tree['nodes'][-1]['refs']=['E2:0'];n=copy.deepcopy(tree['nodes'][-1]);n.update(id='child',parent_id=f.anchor['node_id'],refs=['E1:0'])
        tree['nodes'].append(n);other=copy.deepcopy(n);other.update(id='outside',parent_id='other-parent',refs=['E0:0']);tree['nodes'].append(other)
        value=f.brief();self.assertIn('E1:0',value['priority_context']['anchor_refs']);self.assertNotIn('E0:0',value['priority_context']['anchor_refs'])
    def test_anchor_issue_ranked_before_active_and_files(self):
        f=self.f;n=f.snap['tree']['nodes'][-1];n['refs']=['E0:0']
        other=copy.deepcopy(n);other.update(id='live',parent_id='other',refs=['E2:0']);f.snap['tree']['nodes'].append(other);f.snap['tree']['active_path']=['live']
        f.facts['unresolved_issues']=[dict(id='live',diagnostic='ACTIVE_OTHER'+'x'*220,source_refs=['E2:0'],seq=2,http=[]),
             dict(id='anchor',diagnostic='ANCHOR_BLOCKER'+'x'*220,source_refs=['E0:0'],seq=0,http=[])]+[
             dict(id=str(i),diagnostic='OLD_'+str(i)+'x'*300,source_refs=['E1:0'],seq=1,http=[]) for i in range(40)]
        value=f.brief(max_characters=5200);groups=value['sections'][3]['content']['issues']['grouped']
        self.assertEqual(groups[0]['example']['id'],'anchor');self.assertIn('ANCHOR_BLOCKER',value['preview'])
        self.assertLessEqual(value['budget']['characters'],5200)
    def test_malformed_digest_is_value_error(self):
        for value in (None,[],{},dict(anchor=[]),dict(anchor={'anchor_id':'a'},restoration=None)):
            with self.assertRaises(ValueError):content_digest(value)
            with self.assertRaises(ValueError):validate_brief(value,'x')
    def overflow(self):
        self.f.facts['unresolved_issues']=[dict(id=str(i),seq=1,source_refs=['E1:0'],diagnostic='error'*60) for i in range(30)]
        return self.f.services.brief(self.f.anchor,self.f.snap)
    def synthetic_overflow(self):
        value=self.f.brief();rows=[dict(text='test')];h='idx_'+digest(rows)
        value['overflow_records']={h:rows};value['overflow_index']={h:dict(records_sha256=digest(rows))}
        value['privacy']='known_labeled_patterns_redacted_not_guaranteed_complete'
        value['brief_digest']=content_digest(value);value['binding_digest']=binding_digest(value)
        return value
    def test_overflow_handle_traversal_rejected(self):
        a=self.synthetic_overflow();h=next(iter(a['overflow_records']))
        a['overflow_records']['../../escape']=a['overflow_records'].pop(h);a['overflow_index']['../../escape']=a['overflow_index'].pop(h)
        with self.assertRaisesRegex(ValueError,'handle_invalid'):overflow_bytes(a)
    def test_overflow_single_and_total_byte_limits(self):
        a=self.synthetic_overflow()
        with patch('translator.brief_budget.MAX_OVERFLOW_FILE_BYTES',1):
            with self.assertRaisesRegex(ValueError,'file_limit'):overflow_bytes(a)
        with patch('translator.brief_budget.MAX_OVERFLOW_TOTAL_BYTES',1):
            with self.assertRaisesRegex(ValueError,'total_limit'):overflow_bytes(a)
    def test_overflow_publishes_idempotently_and_detects_tamper(self):
        a=self.synthetic_overflow();target=Path(self.f.tmp.name)/'overflow'
        manifest=publish_overflow(a,target,a['brief_digest'],a['binding_digest'])
        self.assertEqual(manifest,publish_overflow(a,target,a['brief_digest'],a['binding_digest']))
        self.assertEqual(len(list(target.iterdir())),1)
        (target/manifest[0]['path']).write_text('bad')
        with self.assertRaisesRegex(ValueError,'integrity'):publish_overflow(a,target,a['brief_digest'],a['binding_digest'])
    def test_overflow_rejects_unredacted_and_extra_files(self):
        a=self.synthetic_overflow();target=Path(self.f.tmp.name)/'overflow';a.pop('privacy')
        a['brief_digest']=content_digest(a);a['binding_digest']=binding_digest(a)
        with self.assertRaisesRegex(ValueError,'redacted'):publish_overflow(a,target,a['brief_digest'],a['binding_digest'])
        self.assertFalse(target.exists())
        a['privacy']='known_labeled_patterns_redacted_not_guaranteed_complete';a['brief_digest']=content_digest(a);a['binding_digest']=binding_digest(a)
        publish_overflow(a,target,a['brief_digest'],a['binding_digest']);(target/'extra.json').write_text('{}')
        with self.assertRaisesRegex(ValueError,'inventory'):publish_overflow(a,target,a['brief_digest'],a['binding_digest'])
    def test_interrupted_overflow_publish_can_retry_without_partial_target(self):
        a=self.synthetic_overflow();target=Path(self.f.tmp.name)/'overflow'
        with patch('translator.brief_overflow.os.rename',side_effect=OSError('injected publish interruption')):
            with self.assertRaisesRegex(OSError,'injected'):publish_overflow(a,target,a['brief_digest'],a['binding_digest'])
        self.assertFalse(target.exists());self.assertFalse(list(target.parent.glob('.overflow-*')))
        self.assertTrue(publish_overflow(a,target,a['brief_digest'],a['binding_digest']))
    def test_invalid_handle_and_limit_create_no_files(self):
        a=self.synthetic_overflow();target=Path(self.f.tmp.name)/'overflow'
        with patch('translator.brief_budget.MAX_OVERFLOW_FILE_BYTES',1):
            with self.assertRaisesRegex(ValueError,'file_limit'):publish_overflow(a,target,a['brief_digest'],a['binding_digest'])
        self.assertFalse(target.exists());self.assertFalse(list(target.parent.glob('.overflow-*')))
    def test_cross_process_rebuild_reuses_key_and_both_digests(self):
        f=self.f;a=f.services.brief(f.anchor,f.snap,'password=PRIVATE_EXAMPLE')
        args=dict(anchor_id=f.anchor['anchor_id'],scope_id=f.anchor['scope_id'],expected_digest=a['brief_digest'],expected_binding_digest=a['binding_digest'],new_guidance='password=PRIVATE_EXAMPLE')
        code='''import json,sys
from types import SimpleNamespace
from translator.snapshots import SnapshotStore
from translator.read_models import ReaderServices
store=SnapshotStore(sys.argv[1]);run=SimpleNamespace(snapshot_store=store,source=SimpleNamespace(first=0))
svc=ReaderServices(run,existing_key=True);v=svc.rebuild_bound_brief(**json.loads(sys.argv[2]))
print(json.dumps(dict(brief_digest=v['brief_digest'],binding_digest=v['binding_digest'])));store.close()
'''
        p=subprocess.run([sys.executable,'-X','utf8','-c',code,str(f.store.path),json.dumps(args)],capture_output=True,text=True,
                         env=dict(os.environ,PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1'))
        self.assertEqual(p.returncode,0,p.stderr);self.assertEqual(json.loads(p.stdout),{k:a[k] for k in ('brief_digest','binding_digest')})
        self.assertNotIn('PRIVATE_EXAMPLE',str(a))
    def test_missing_or_changed_key_fails_without_regeneration(self):
        f=self.f;a=f.services.brief(f.anchor,f.snap);p=f.store.path.parent/'reader-facts.key';key=p.read_bytes();p.unlink()
        with self.assertRaisesRegex(ValueError,'key_missing'):f.services.rebuild_bound_brief(f.anchor['anchor_id'],f.anchor['scope_id'],a['brief_digest'],a['binding_digest'])
        self.assertFalse(p.exists());p.write_bytes(b'z'*32)
        with self.assertRaisesRegex(ValueError,'identity_mismatch'):ReaderServices(f.run,existing_key=True)
        p.write_bytes(key)
    def test_memory_reader_not_branch_source(self):
        store=SnapshotStore(None)
        try:
            svc=ReaderServices(SimpleNamespace(snapshot_store=store,source=SimpleNamespace(first=0)))
            with self.assertRaisesRegex(ValueError,'persistent_snapshot'):svc.rebuild_bound_brief('a','s','a'*64,'b'*64)
        finally:store.close()


class SourceMapTests(unittest.TestCase):
    def setUp(self):
        self.s=SnapshotStore(None);self.map=NativeSourceMap(self.s)
        self.row=dict(external_session_id='native',task_id='t',run_id='r',epoch=1,native_seq=10,source_seq=20,
            scope_id='scope',dataset_id='data',tree_run_id='tree',replay_generation=0,source_epoch=1)
    def tearDown(self):self.s.close()
    def test_mapping_idempotence_and_conflict(self):
        r=self.map.bind(self.row);self.assertEqual(self.map.bind(r),r)
        r['source_seq']+=1
        with self.assertRaisesRegex(ValueError,'immutable_conflict'):self.map.bind(r)
    def test_reject_alias_run_generation_and_nonmonotonic(self):
        self.map.bind(self.row)
        for changes in (dict(native_seq=11,source_seq=19),dict(native_seq=11,source_seq=21,replay_generation=1),dict(native_seq=11,source_seq=21,run_id='other')):
            with self.assertRaises(ValueError):self.map.bind(dict(self.row,**changes))
    def test_receipt_requires_consumed_reply_and_same_source(self):
        a=self.map.bind(self.row);b=self.map.bind(dict(a,native_seq=11,source_seq=21))
        self.map.event(b,'d','reply_completed');self.assertEqual(self.map.receipt(a,'d')['replied'],'unconfirmed')
        self.map.event(a,'d','consumed')
        snapshot=dict(scope_id='scope',identity=dict(dataset_id='data',tree_run_id='tree',replay_generation=0,source_epoch=1,semantic_seq=21))
        self.assertEqual(self.map.receipt(a,'d',snapshot)['tree_updated'],'confirmed')
        snapshot['identity']['replay_generation']=1
        self.assertEqual(self.map.receipt(a,'d',snapshot)['tree_updated'],'unconfirmed')
        self.assertEqual(self.map.receipt(dict(a,run_id='other'),'d',snapshot)['replied'],'unconfirmed')
    def test_idle_and_unregistered_events_not_accepted(self):
        with self.assertRaisesRegex(ValueError,'unsupported'):self.map.event(self.row,'d','idle')
        with self.assertRaisesRegex(ValueError,'registered'):self.map.event(self.row,'d','consumed')
    def test_reply_before_consumption_sequence_rejected(self):
        a=self.map.bind(self.row);self.map.event(a,'d','consumed')
        with self.assertRaisesRegex(ValueError,'order_conflict'):self.map.event(a,'d','reply_completed')

if __name__=='__main__':unittest.main()
