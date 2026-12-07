# coding: utf-8
import copy
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from build_identity import loaded_identity, capture
from translator.reader import ReaderAPI
from translator.snapshots import SnapshotStore, SnapshotError
from test_translator_runtime import FixtureClient, run


class Step23Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'snapshots.sqlite3'
        self.run=run(FixtureClient());self.store=SnapshotStore(self.path)
        self.run.enable_snapshots(self.store);self.run.scheduler.resume()
        self.assertTrue(self.run.tick());self.api=ReaderAPI(self.run)

    def tearDown(self):
        self.store.close();self.tmp.cleanup()

    def test_loaded_identity_does_not_reread_changed_disk(self):
        before=loaded_identity()
        with patch('build_identity.capture',side_effect=RuntimeError('must not reread')):
            self.assertEqual(before,loaded_identity())
        self.assertEqual(set(before['fingerprints']),{'backend','plugin','reader','protocol'})
        self.assertTrue(before['capabilities']['free_chat_isolation'])

    def test_identity_is_defensive_copy(self):
        a=loaded_identity();a['fingerprints']['backend']='tampered'
        self.assertNotEqual(a,loaded_identity())

    def test_reader_handshake(self):
        result=self.api.get('/api/reader/state')
        self.assertEqual(result['build']['runtime_protocol'],1)
        self.assertEqual(result['build']['reader_schema'],'humanloop.reader-api/v1')

    def test_dashboard_does_not_hold_scheduler_lock(self):
        entered=threading.Event();release=threading.Event();out=[]
        original=self.run.read_models.dashboard
        def slow(value):
            entered.set();release.wait(3);return original(value)
        self.run.read_models.dashboard=slow
        t=threading.Thread(target=lambda:out.append(self.api.get('/api/reader/dashboard')))
        t.start();self.assertTrue(entered.wait(2))
        try:
            acquired=self.run.scheduler.lock.acquire(timeout=.25)
            self.assertTrue(acquired)
            if acquired:self.run.scheduler.lock.release()
        finally:release.set();t.join(4)
        self.assertEqual(len(out),1)

    def test_seek_during_read_discards_result(self):
        original=self.run.read_models.dashboard
        def changing(value):
            result=original(value)
            self.run.scheduler.seek(-1,preserve_observed=True)
            return result
        self.run.read_models.dashboard=changing
        with self.assertRaisesRegex(SnapshotError,'snapshot_scope_changed'):
            self.api.get('/api/reader/dashboard')

    def test_risk_state_remains_readable_during_cold_fact_derivation(self):
        entered=threading.Event();release=threading.Event();errors=[]
        facts=self.run.read_models.facts;original=facts._advance
        with self.store.lock,self.store.db:
            self.store.db.execute('DELETE FROM reader_facts')
        def slow(seq):
            entered.set();release.wait(3);return original(seq)
        facts._advance=slow
        def read():
            try:self.api.get('/api/reader/dashboard')
            except Exception as e:errors.append(e)
        t=threading.Thread(target=read);t.start();self.assertTrue(entered.wait(2))
        try:
            result=self.api.get('/api/reader/state')
            self.assertIn('risk_feed',result)
            self.assertTrue(t.is_alive())
        finally:release.set();t.join(4)
        self.assertFalse(errors)

    def test_observer_assets_and_html_share_captured_fingerprint(self):
        from translator.observer import Observer
        o=Observer(self.run)
        try:
            self.assertIn(o.build['fingerprints']['reader'],o.reader_html)
            self.assertEqual(o.reader_assets['reader.js'],Path('translator/reader_app.js').read_bytes())
            self.assertEqual(o.build,self.api.get('/api/reader/state')['build'])
        finally:o.server.server_close()

    def add_risk(self):
        body=self.store.get(self.run.latest_snapshot['snapshot_id'])
        body['tree']['version']+=1;body['tree']['through_seq']+=1
        body['identity']['tree_version']+=1;body['identity']['semantic_seq']+=1
        body['alignment_check']=dict(verdict='blocked',findings=[])
        for k in ('snapshot_id','scope_id','ordinal','previous_snapshot_id','schema_version'):body.pop(k,None)
        return self.store.append(body)

    def test_risk_survives_snapshot_body_removal_in_test_copy(self):
        meta=self.add_risk();before=self.store.risks(meta['scope_id'])
        with self.store.lock,self.store.db:
            self.store.db.execute('DELETE FROM accepted_ops WHERE snapshot_id=?',(meta['snapshot_id'],))
            self.store.db.execute('DELETE FROM snapshots WHERE id=?',(meta['snapshot_id'],))
        self.assertEqual(before,self.store.risks(meta['scope_id']))
        self.assertEqual(len(before['items']),1)

    def test_risk_cursor_and_scope_are_independent(self):
        meta=self.add_risk();feed=self.store.risks(meta['scope_id'])
        self.assertFalse(self.store.risks(meta['scope_id'],feed['cursor'])['items'])
        self.assertFalse(self.store.risks('another-scope')['items'])

    def test_old_database_migration_preserves_snapshot_ids(self):
        meta=self.add_risk();snapshot=self.store.get(meta['snapshot_id'])
        with self.store.lock,self.store.db:
            self.store.db.execute('DELETE FROM risk_events')
            self.store.db.execute('DELETE FROM reader_migrations')
        self.store.close();self.store=SnapshotStore(self.path)
        self.assertEqual(snapshot,self.store.get(meta['snapshot_id']))
        self.assertEqual(self.store.risks(meta['scope_id'])['items'][0]['risk']['verdict'],'blocked')


if __name__=='__main__':unittest.main()
