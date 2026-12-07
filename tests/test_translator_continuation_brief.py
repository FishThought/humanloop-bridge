import copy,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from translator.brief_preview import compile_brief
from translator.brief_budget import validate_brief
from translator.continuation_contract import resolve_restore,remap_protected_paths
from translator.snapshots import SnapshotStore
from test_translator_runtime import FixtureClient,run


class BriefContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=SnapshotStore(Path(self.tmp.name)/'read.sqlite3');self.run=run(FixtureClient())
        self.run.enable_snapshots(self.store);self.run.scheduler.resume();assert self.run.tick()
        self.snap=self.store.get(self.run.latest_snapshot['snapshot_id']);self.services=self.run.read_models
        self.anchor=self.services.anchors.create(self.snap,'C01');self.facts=self.services.on_snapshot(self.snap['snapshot_id'])
    def tearDown(self):self.store.close();self.tmp.cleanup()
    def brief(self,**kw):return compile_brief(self.anchor,self.snap,self.facts,**kw)
    def test_l1_even_if_current_workspace_exists(self):
        self.assertEqual(resolve_restore(self.anchor)['restore_level'],'L1_context_only')
    def test_digest_deterministic_and_validated(self):
        a=self.brief();b=self.brief();self.assertEqual(a['brief_digest'],b['brief_digest'])
        self.assertEqual(validate_brief(a,a['brief_digest']),a['prompt_body'])
    def test_guidance_changes_digest(self):
        self.assertNotEqual(self.brief()['brief_digest'],self.brief(new_guidance='核对文件')['brief_digest'])
    def test_tampered_preview_rejected(self):
        a=self.brief();a['preview']+='tamper'
        with self.assertRaisesRegex(ValueError,'digest_mismatch'):validate_brief(a,a['brief_digest'])
    def test_large_facts_compact_without_loss(self):
        self.facts['unresolved_issues']=[dict(id=str(i),diagnostic='same error '+str(i%3),seq=2,source_refs=['E2:0'],occurrences=1,http=[403]) for i in range(500)]
        a=self.brief(max_characters=4000)
        self.assertEqual(a['budget']['status'],'compacted_with_index');self.assertLessEqual(a['budget']['characters'],4000)
        all_rows=[x for rows in a['overflow_records'].values() for x in rows]
        self.assertEqual(len(all_rows),500);validate_brief(a,a['brief_digest'])
    def test_corrupt_overflow_rejected(self):
        self.facts['unresolved_issues']*=100
        a=self.brief(max_characters=2200)
        handle=next(iter(a['overflow_records']));a['overflow_records'][handle].append(dict(fake=True))
        with self.assertRaisesRegex(ValueError,'overflow_integrity'):validate_brief(a,a['brief_digest'])
    def test_required_guidance_and_goal_never_truncated(self):
        self.snap['task']['effective_goal']=dict(text='GOAL'*1000)
        a=self.brief(new_guidance='DO_NOT_DROP',max_characters=1000)
        self.assertEqual(a['budget']['status'],'mandatory_content_exceeds_budget')
        self.assertIn('DO_NOT_DROP',a['preview']);self.assertIn('GOAL'*1000,a['preview'])
        with self.assertRaisesRegex(ValueError,'mandatory_budget'):validate_brief(a,a['brief_digest'])
    def test_wrong_cut_or_fact_identity_rejected(self):
        self.facts['through_seq']+=1
        with self.assertRaisesRegex(ValueError,'fact_snapshot'):self.brief()
    def test_future_postscript_is_explicit_and_changes_digest(self):
        later=copy.deepcopy(self.snap);later['snapshot_id']='f'*64;later['identity']['semantic_seq']+=1
        later['memory']['ruled_out_attempts']=[dict(id='later',reason='later reason',source_refs=['E3:0'])]
        a=self.brief(postscript=later);self.assertEqual(a['postscript']['source_seq'],3)
        self.assertNotIn('later reason',a['preview']);self.assertNotEqual(a['brief_digest'],self.brief()['brief_digest'])
    def test_redaction_precedes_final_digest(self):
        a=self.services.brief(self.anchor,self.snap,'password=DO_NOT_EXPORT_12345')
        self.assertNotIn('DO_NOT_EXPORT_12345',str(a));validate_brief(a,a['brief_digest'])
    def test_preview_does_not_call_model(self):
        before=len(self.run.client.calls);self.services.brief(self.anchor,self.snap)
        self.assertEqual(before,len(self.run.client.calls))
    def test_paths_remap_inside_only(self):
        root=Path(self.tmp.name);p=root/'parent';b=root/'branch';outside=root/'other'
        value=remap_protected_paths([str(p/'config'),str(outside)],str(p),str(b))
        self.assertIn(str(b/'config').lower(),[x.lower() for x in value['protected_paths']])
        self.assertEqual(len(value['external_protected_paths']),1)
    def test_exact_l2_requires_verified_blob_and_binding(self):
        from test_checkpoint_freeze import CheckpointFreezeTests
        from checkpoint_freeze import digest
        fixture=CheckpointFreezeTests();fixture.setUp()
        try:
            cid=fixture.plan()['checkpoint_id'];context=fixture.report(cid)['context']
            binding=dict(anchor_id=self.anchor['anchor_id'],snapshot_id=self.anchor['snapshot_id'],scope_id=self.anchor['scope_id'],
                dataset_id=self.anchor['identity']['dataset_id'],tree_run_id=self.anchor['identity']['tree_run_id'],
                replay_generation=self.anchor['identity']['replay_generation'],snapshot_seq=self.anchor['snapshot_seq'],
                parent_task_id=fixture.tid,checkpoint_id=cid,freeze_sha256=digest(context))
            result=resolve_restore(self.anchor,binding,fixture.store);self.assertEqual(result['restore_level'],'L2_workspace_restorable')
            self.assertFalse(result['restore_verified'])
            with patch.object(fixture.store,'read_blob',side_effect=OSError('missing')):
                self.assertEqual(resolve_restore(self.anchor,binding,fixture.store)['restore_level'],'L1_context_only')
            binding['snapshot_seq']+=1
            with self.assertRaisesRegex(ValueError,'binding_mismatch'):resolve_restore(self.anchor,binding,fixture.store)
        finally:fixture.tearDown()

if __name__=='__main__':unittest.main()
