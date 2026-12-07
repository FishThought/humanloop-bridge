"""Read-only facade over server-registered snapshot databases; no raw tape guessed."""
import json
import threading
from types import SimpleNamespace
from .read_models import ReaderServices
from .snapshots import SnapshotStore,SnapshotError
from .anchors import AnchorStore
from .search import SearchIndex
from .usage_ledger import UsageLedger
from .reader import ReaderAPI
from distiller.signals import digest


class PersistedServices(ReaderServices):
    def __init__(self,run,key):
        self.run=run;self.store=run.snapshot_store;self.facts=SimpleNamespace(key=key)
        for name,cls in (('anchors',AnchorStore),('search',SearchIndex),('usage',UsageLedger)):
            obj=cls.__new__(cls);obj.store=self.store;setattr(self,name,obj)
    def on_snapshot(self,snapshot_id):
        row=self.store.db.execute("SELECT body,hash FROM reader_facts WHERE snapshot_id=? AND revision='reader-facts/v1'",(snapshot_id,)).fetchone()
        if not row:raise SnapshotError('persisted_facts_missing_open_original_reader')
        value=json.loads(row[0])
        if digest(value)!=row[1]:raise SnapshotError('persisted_facts_integrity_error')
        return value


def read_registered(readers,source_id,path,build):
    source,db,key=readers._open(source_id)
    try:
        store=SnapshotStore.__new__(SnapshotStore);store.db=db;store.lock=threading.RLock();store.path=source['snapshot_db_path']
        scope=source.get('scope_id')
        row=db.execute('SELECT body,hash FROM snapshots WHERE (? IS NULL OR scope=?) ORDER BY created DESC,ordinal DESC LIMIT 1',(scope,scope)).fetchone()
        value=store._decode(row);i=value['identity'];seq=i['semantic_seq']
        run=SimpleNamespace(snapshot_store=store,tree_run_id=i['tree_run_id'],records=[],read_only=True,reader_build=build,
                            reader_error=None,reader_warnings=['registered_snapshot_mirror_raw_tape_not_mounted'],usage_persistence_failures=0)
        run.scheduler=SimpleNamespace(lock=store.lock,tree=value['tree'],semantic_committed_seq=seq,static_visible_seq=seq,
            raw_seen_seq=seq,pending_events=0,replay_generation=i['replay_generation'],source_epoch=i['source_epoch'],route_binding_id=i['route_id'],state='recorded_only')
        run.ensure_snapshot=lambda:store.metadata(value)
        run.source=SimpleNamespace(first=0,last=-1,rows=[])
        run.formal_verification_provider=lambda snapshot:readers.store.tasks.frozen_verification.bound(source_id,source,snapshot)
        run.read_models=PersistedServices(run,key)
        return ReaderAPI(run).get(path)
    finally:db.close()
