# coding: utf-8
"""Offline regression cases for Step 2.1; no host/model is needed."""
import copy
import tempfile
import unittest
from pathlib import Path
from translator.snapshots import SnapshotStore,SnapshotError,snapshot_body
from translator.projector import project_subtree
from translator.reader import ReaderAPI
from test_translator_runtime import FixtureClient,run


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'snapshots.sqlite3'
        self.run=run(FixtureClient());self.store=SnapshotStore(self.path);self.run.enable_snapshots(self.store)
        self.seed=self.run.latest_snapshot;self.api=ReaderAPI(self.run)
    def tearDown(self):self.store.close();self.tmp.cleanup()
    def commit(self):
        self.run.scheduler.resume();self.assertTrue(self.run.tick());return self.run.latest_snapshot
    def test_commit_persists_complete_tree_and_memory(self):
        latest=self.commit();value=self.store.get(latest['snapshot_id'])
        self.assertEqual(value['tree'],self.run.scheduler.tree);self.assertEqual(value['memory'],self.run.scheduler.memory)
        self.assertEqual(value['previous_snapshot_id'],self.seed['snapshot_id']);self.assertTrue(value['accepted_ops'])
    def test_restart_keeps_immutable_old_version(self):
        self.commit();self.store.close();self.store=SnapshotStore(self.path)
        self.assertEqual(self.store.get(self.seed['snapshot_id'])['tree']['nodes'],[])
    def test_duplicate_publish_idempotent(self):
        self.commit();old=self.store.get(self.run.latest_snapshot['snapshot_id'])
        body={k:v for k,v in old.items() if k not in ('snapshot_id','scope_id','ordinal','previous_snapshot_id','schema_version')}
        self.assertEqual(self.store.append(body)['snapshot_id'],old['snapshot_id'])
    def test_changed_duplicate_publish_rejected(self):
        body=self.store.get(self.seed['snapshot_id']);body['tree']['now_caption']='tampered'
        body={k:v for k,v in body.items() if k not in ('snapshot_id','scope_id','ordinal','previous_snapshot_id','schema_version')}
        with self.assertRaisesRegex(SnapshotError,'immutable_snapshot_collision'):self.store.append(body)
    def test_scope_generation_invalidates_old_reader_request(self):
        self.commit();self.run.scheduler.seek(-1,preserve_observed=True)
        with self.assertRaisesRegex(SnapshotError,'snapshot_scope_changed'):self.api.get('/api/reader/snapshot?id='+self.seed['snapshot_id'])
    def test_old_evidence_request_cannot_borrow_latest_seq(self):
        self.commit()
        with self.assertRaisesRegex(SnapshotError,'evidence_not_in_displayed_snapshot'):self.api.get('/api/reader/evidence?id='+self.seed['snapshot_id']+'&ref=E2:0')
    def test_focus_does_not_change_backend_or_call_model(self):
        latest=self.commit();tree=copy.deepcopy(self.run.scheduler.tree);calls=len(self.run.client.calls)
        value=self.api.get('/api/reader/snapshot?id='+latest['snapshot_id']+'&focus=A01')
        self.assertEqual(value['focus_root_id'],'A01');self.assertEqual(self.run.scheduler.tree,tree);self.assertEqual(len(self.run.client.calls),calls)
    def test_cluster_children_are_view_only_evidence(self):
        latest=self.commit();p=self.api.get('/api/reader/snapshot?id='+latest['snapshot_id']+'&focus=C01')
        self.assertTrue(all(n.get('view_only') for n in p['nodes'][1:]));self.assertEqual(p['breadcrumbs'][-1]['node_id'],'C01')
    def test_projection_never_exceeds_nine_cards(self):
        self.commit();value=self.store.get(self.run.latest_snapshot['snapshot_id'])
        for i in range(30):value['tree']['nodes'].append(dict(id='Cextra%d'%i,kind='cluster',parent_id='A01',title='fixture child',status='in_progress',refs=[]))
        for offset in (0,7,14,28):self.assertLessEqual(len(project_subtree(value,'A01',offset)['nodes']),9)
    def test_diff_compares_pinned_version_to_latest(self):
        latest=self.commit();diff=self.store.diff(self.seed['snapshot_id'],latest['snapshot_id'],latest['scope_id'])
        self.assertEqual(diff['commits'],1);self.assertEqual(len(diff['changes']),3)
    def test_storage_failure_does_not_publish_or_retry_llm(self):
        self.store.max_bytes=0;self.run.scheduler.resume();self.assertFalse(self.run.tick())
        self.assertEqual(self.run.scheduler.semantic_committed_seq,-1);self.assertEqual(len(self.run.client.calls),1)
        self.assertEqual(self.run.scheduler.state,'degraded_paused');self.assertEqual(self.run.records[-1]['status'],'snapshot_persistence_failed')
    def test_paging_full_tree_does_not_reduce_model_frontier(self):
        latest=self.commit();result=self.api.get('/api/reader/tree?id='+latest['snapshot_id']+'&limit=1')
        self.assertEqual(len(result['nodes']),1);self.assertEqual(result['total'],3);self.assertEqual(result['next_offset'],1)


if __name__=='__main__':unittest.main()
