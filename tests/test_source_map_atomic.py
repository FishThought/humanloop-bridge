import concurrent.futures,tempfile,threading,unittest
from pathlib import Path
from types import SimpleNamespace
from translator.snapshots import SnapshotStore
from translator.source_map import NativeSourceMap
from translator.read_models import ReaderServices


class DelayedCursor:
    def __init__(self,cursor,barrier):self.cursor=cursor;self.barrier=barrier
    def fetchall(self):
        rows=self.cursor.fetchall()
        try:self.barrier.wait(timeout=.3)
        except threading.BrokenBarrierError:pass
        return rows
    def fetchone(self):
        row=self.cursor.fetchone()
        try:self.barrier.wait(timeout=.3)
        except threading.BrokenBarrierError:pass
        return row


class Connection:
    def __init__(self,db,barrier):self.db=db;self.barrier=barrier
    def __getattr__(self,key):return getattr(self.db,key)
    def __enter__(self):self.db.__enter__();return self
    def __exit__(self,*args):return self.db.__exit__(*args)
    def execute(self,sql,*args):
        cursor=self.db.execute(sql,*args)
        return DelayedCursor(cursor,self.barrier) if sql.startswith('SELECT native_seq,source_seq FROM native_source_map') or sql.startswith('SELECT source_seq FROM native_source_map WHERE origin=? AND native_seq>') else cursor


class AtomicMappingTests(unittest.TestCase):
    def row(self):
        return dict(external_session_id='session',task_id='t',run_id='r',epoch=1,native_seq=10,source_seq=20,
            scope_id='scope',dataset_id='data',tree_run_id='tree',replay_generation=0,source_epoch=0)
    def test_two_connections_cannot_publish_inverted_sequence(self):
        with tempfile.TemporaryDirectory() as d:
            stores=[SnapshotStore(Path(d)/'read.sqlite3') for _ in range(2)];maps=[NativeSourceMap(s) for s in stores]
            barrier=threading.Barrier(2)
            for s in stores:s.db=Connection(s.db,barrier)
            rows=[self.row(),dict(self.row(),native_seq=11,source_seq=19)]
            def bind(i):
                try:maps[i].bind(rows[i]);return True
                except ValueError:return False
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(bind,range(2)))
                self.assertEqual(sum(results),1)
                self.assertEqual(stores[0].db.execute('SELECT COUNT(*) FROM native_source_map').fetchone()[0],1)
            finally:
                for s in stores:s.close()
    def test_conflict_rolls_back_and_next_mapping_succeeds(self):
        store=SnapshotStore(None);m=NativeSourceMap(store)
        try:
            a=m.bind(self.row())
            with self.assertRaisesRegex(ValueError,'non_monotonic'):m.bind(dict(a,native_seq=11,source_seq=19))
            self.assertFalse(store.db.in_transaction)
            m.bind(dict(a,native_seq=11,source_seq=21))
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM native_source_map').fetchone()[0],2)
        finally:store.close()
    def test_outer_transaction_not_committed_or_rolled_back(self):
        store=SnapshotStore(None);m=NativeSourceMap(store)
        try:
            store.db.execute('BEGIN IMMEDIATE')
            with self.assertRaisesRegex(ValueError,'own_transaction'):m.bind(self.row())
            self.assertTrue(store.db.in_transaction);store.db.rollback()
            m.bind(self.row())
        finally:store.close()
    def test_duplicate_events_idempotent_and_conflict_atomic(self):
        store=SnapshotStore(None);m=NativeSourceMap(store)
        try:
            a=m.bind(self.row());b=m.bind(dict(a,native_seq=11,source_seq=21))
            m.event(a,'d','consumed');m.event(a,'d','consumed')
            with self.assertRaisesRegex(ValueError,'order_conflict'):m.event(a,'d','reply_completed')
            m.event(b,'d','reply_completed');self.assertEqual(m.receipt(a,'d')['replied'],'confirmed')
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM native_delivery_events').fetchone()[0],2)
        finally:store.close()
    def test_registered_key_missing_before_any_facts_not_recreated(self):
        with tempfile.TemporaryDirectory() as d:
            store=SnapshotStore(Path(d)/'reader.sqlite3');run=SimpleNamespace(snapshot_store=store,source=SimpleNamespace(first=0))
            try:
                ReaderServices(run);key=Path(d)/'reader-facts.key';key.unlink()
                self.assertEqual(store.db.execute('SELECT COUNT(*) FROM reader_facts').fetchone()[0],0)
                with self.assertRaisesRegex(ValueError,'key_missing'):ReaderServices(run)
                self.assertFalse(key.exists())
            finally:store.close()

if __name__=='__main__':unittest.main()
