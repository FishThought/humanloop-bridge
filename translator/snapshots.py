# coding: utf-8
"""Private immutable read snapshots and accepted-op journal; never invokes an LLM."""
import copy
import json
import hashlib
import os
import sqlite3
import threading
import time
from pathlib import Path
from distiller.signals import digest,wire

SCHEMA='humanloop.tree-snapshot/v1'


class SnapshotError(RuntimeError):pass


class SnapshotStore:
    def __init__(self,path,max_bytes=256*1024*1024):
        self.path=Path(path).resolve() if path is not None else None
        if self.path:self.path.parent.mkdir(parents=True,exist_ok=True)
        self.max_bytes=max_bytes;self.lock=threading.RLock()
        self.db=sqlite3.connect(str(self.path) if self.path else ':memory:',check_same_thread=False,timeout=10)
        self.db.execute('PRAGMA journal_mode=WAL');self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS snapshots (
          id TEXT PRIMARY KEY, scope TEXT NOT NULL, dataset TEXT NOT NULL, run TEXT NOT NULL,
          generation INTEGER NOT NULL, version INTEGER NOT NULL, seq INTEGER NOT NULL,
          ordinal INTEGER NOT NULL, previous TEXT, body TEXT NOT NULL, hash TEXT NOT NULL,
          created REAL NOT NULL, UNIQUE(scope,version), UNIQUE(scope,ordinal));
          CREATE INDEX IF NOT EXISTS snapshot_scope_seq ON snapshots(scope,seq);
          CREATE TABLE IF NOT EXISTS accepted_ops (
            snapshot_id TEXT PRIMARY KEY REFERENCES snapshots(id), request_hash TEXT,
            ops TEXT NOT NULL, schema_revision TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS risk_events (
            scope TEXT NOT NULL, ordinal INTEGER NOT NULL, snapshot_id TEXT NOT NULL,
            body TEXT NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(scope,ordinal));
          CREATE TABLE IF NOT EXISTS reader_migrations (name TEXT PRIMARY KEY);''')
        # One-time migration preserves old snapshot IDs and cursor ordinals.
        if not self.db.execute("SELECT 1 FROM reader_migrations WHERE name='independent_risks_v1'").fetchone():
            for row in self.db.execute('SELECT body,hash FROM snapshots').fetchall():
                self._record_risk(self._decode(row))
            self.db.execute("INSERT INTO reader_migrations VALUES ('independent_risks_v1')")
        self.db.commit()
        try:
            if self.path:os.chmod(str(self.path),0o600)
        except OSError:pass

    @staticmethod
    def scope(identity):
        return digest({k:identity[k] for k in ('dataset_id','tree_run_id','route_id','replay_generation','source_epoch')})

    @staticmethod
    def metadata(value):
        return {k:copy.deepcopy(value[k]) for k in ('snapshot_id','scope_id','identity','ordinal','previous_snapshot_id','provenance')}

    def _decode(self,row):
        if row is None:raise SnapshotError('snapshot_not_found')
        value=json.loads(row[0])
        if digest(value)!=row[1]:raise SnapshotError('snapshot_integrity_error')
        return value

    def append(self,body):
        body=copy.deepcopy(body);body['schema_version']=SCHEMA
        ident=body['identity'];scope=self.scope(ident)
        tree=body['tree'];seq=ident['semantic_seq'];version=ident['tree_version']
        if tree['dataset_id']!=ident['dataset_id'] or tree['through_seq']!=seq or tree['version']!=version:raise SnapshotError('snapshot_identity_mismatch')
        if any(type(ident[k]) is not int for k in ('semantic_seq','tree_version','replay_generation','source_epoch')):raise SnapshotError('invalid_snapshot_identity')
        with self.lock:
            try:
                self.db.execute('BEGIN IMMEDIATE')
                existing=self.db.execute('SELECT body,hash FROM snapshots WHERE scope=? AND version=?',(scope,version)).fetchone()
                if existing:
                    old=self._decode(existing)
                    body.update(scope_id=scope,ordinal=old['ordinal'],previous_snapshot_id=old['previous_snapshot_id'],snapshot_id=old['snapshot_id'])
                    if body!=old:raise SnapshotError('immutable_snapshot_collision')
                    self.db.rollback();return self.metadata(old)
                row=self.db.execute('SELECT body,hash FROM snapshots WHERE scope=? ORDER BY ordinal DESC LIMIT 1',(scope,)).fetchone()
                previous=self._decode(row) if row else None
                body.update(scope_id=scope,ordinal=previous['ordinal']+1 if previous else 0,
                            previous_snapshot_id=previous['snapshot_id'] if previous else None)
                if previous and version==previous['identity']['tree_version']:
                    # A caller may repeat a publish after a response was lost.
                    for k in ('ordinal','previous_snapshot_id'):body[k]=previous[k]
                    body['snapshot_id']=previous['snapshot_id']
                    if body!=previous:raise SnapshotError('immutable_snapshot_collision')
                    self.db.rollback();return self.metadata(previous)
                if previous and (version!=previous['identity']['tree_version']+1 or seq<=previous['identity']['semantic_seq']):raise SnapshotError('noncontiguous_snapshot_commit')
                body['snapshot_id']=digest(dict(scope=scope,version=version,seq=seq,body=digest(body)))
                encoded=wire(body)
                size=sum(p.stat().st_size for p in (self.path,Path(str(self.path)+'-wal')) if p.exists()) if self.path else self.db.execute('SELECT COALESCE(SUM(LENGTH(body)),0) FROM snapshots').fetchone()[0]
                if size+len(encoded.encode('utf-8'))*2>self.max_bytes:raise SnapshotError('snapshot_storage_limit_no_eviction')
                self.db.execute('INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                    (body['snapshot_id'],scope,ident['dataset_id'],ident['tree_run_id'],ident['replay_generation'],version,seq,body['ordinal'],body['previous_snapshot_id'],encoded,digest(body),time.time()))
                self.db.execute('INSERT INTO accepted_ops VALUES (?,?,?,?)',
                    (body['snapshot_id'],body.get('request_hash'),wire(body.get('accepted_ops',[])),body.get('proposal_schema','humanloop.translator-output/v1')))
                self._record_risk(body)
                self.db.commit();return self.metadata(body)
            except Exception as e:
                self.db.rollback()
                if isinstance(e,SnapshotError):raise
                raise SnapshotError('snapshot_persistence_failed:'+type(e).__name__) from e

    def get(self,ident,scope=None):
        if not isinstance(ident,str) or len(ident)!=64 or any(c not in '0123456789abcdef' for c in ident):raise SnapshotError('invalid_snapshot_id')
        with self.lock:
            value=self._decode(self.db.execute('SELECT body,hash FROM snapshots WHERE id=?',(ident,)).fetchone())
        if scope is not None and value['scope_id']!=scope:raise SnapshotError('snapshot_scope_changed')
        return value

    def list(self,scope,before=None,limit=40):
        if not 1<=limit<=100:raise SnapshotError('snapshot_page_limit')
        with self.lock:
            rows=self.db.execute('SELECT body,hash FROM snapshots WHERE scope=? AND ordinal<? ORDER BY ordinal DESC LIMIT ?',
                                 (scope,before if before is not None else 2**62,limit)).fetchall()
        values=[self.metadata(self._decode(row)) for row in rows]
        return dict(items=values,next_before=values[-1]['ordinal'] if len(values)==limit else None)

    def diff(self,old_id,new_id,scope):
        old=self.get(old_id,scope);new=self.get(new_id,scope)
        if old['ordinal']>new['ordinal']:raise SnapshotError('reverse_snapshot_diff')
        before={n['id']:n for n in old['tree']['nodes']};after={n['id']:n for n in new['tree']['nodes']}
        changed=[]
        for key,n in after.items():
            if key not in before:changed.append(dict(node_id=key,kind='added'))
            elif n!=before[key]:
                fields=sorted(k for k in set(n)|set(before[key]) if n.get(k)!=before[key].get(k))
                changed.append(dict(node_id=key,kind='updated',fields=fields))
        for key in before.keys()-after.keys():changed.append(dict(node_id=key,kind='removed'))
        return dict(from_snapshot_id=old_id,to_snapshot_id=new_id,commits=new['ordinal']-old['ordinal'],changes=changed,
                    transition_changes=[e for e in new['tree'].get('transitions',[]) if e not in old['tree'].get('transitions',[])])

    def _record_risk(self,value):
        a=value.get('alignment_check')
        if a and (a.get('verdict') in ('drifting','blocked','unverified_claim') or any(f.get('kind') in ('boundary_violation','unverified_finish','repeated_stuck') for f in a.get('findings',[]))):
            event=dict(metadata=self.metadata(value),risk=a)
            self.db.execute('INSERT OR IGNORE INTO risk_events VALUES (?,?,?,?,?)',
                (value['scope_id'],value['ordinal'],value['snapshot_id'],wire(event),digest(event)))

    def risks(self,scope,after=0):
        with self.lock:
            rows=self.db.execute('SELECT body,hash,ordinal FROM risk_events WHERE scope=? AND ordinal>? ORDER BY ordinal LIMIT 40',(scope,after)).fetchall()
        items=[];cursor=after
        for row in rows:
            event=json.loads(row[0])
            if digest(event)!=row[1]:raise SnapshotError('risk_integrity_error')
            items.append(event);cursor=row[2]
        return dict(scope_id=scope,cursor=cursor,items=items)

    def close(self):
        with self.lock:self.db.close()


def snapshot_body(run,tree,memory,record=None,provenance='live_accepted_commit'):
    s=run.scheduler;r=record or {};packet=r.get('packet',{});identity=packet.get('identity',{})
    return dict(identity=dict(dataset_id=tree['dataset_id'],tree_run_id=run.tree_run_id,route_id=s.route_binding_id,
                    replay_generation=s.replay_generation,source_epoch=s.source_epoch,tree_version=tree['version'],semantic_seq=tree['through_seq']),
                tree=tree,memory=memory,contract=packet.get('task',{}).get('contract',run.contract),task=packet.get('task',{}),
                alignment_check=r.get('proposal',{}).get('alignment_check'),display_previews=r.get('display_previews',{}),
                batch_diff=r.get('batch_diff',[]),boundary_markers=r.get('boundary_markers',[]),
                accepted_ops=r.get('proposal',{}).get('ops',[]),request_hash=identity.get('request_hash'),
                proposal_schema=r.get('proposal',{}).get('schema_version','humanloop.translator-output/v1'),
                reducer_sha256=hashlib.sha256(Path(__file__).with_name('reducer.py').read_bytes()).hexdigest(),
                prompt_revision=r.get('prompt_revision'),protocol=r.get('protocol'),
                delta_blocks=packet.get('delta_blocks',[]),evidence_catalog=packet.get('carry',{}).get('evidence_catalog',[]),
                static_seq=min(s.static_visible_seq,identity.get('through_seq',tree['through_seq'])),
                provenance=provenance)
