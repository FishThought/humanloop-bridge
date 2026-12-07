"""Trusted-adapter-only native/recorder correlation. No clock or idle heuristics."""
import json
from contextlib import contextmanager
from distiller.signals import digest,wire

ORIGIN=('external_session_id','task_id','run_id','epoch')
TARGET=('scope_id','dataset_id','tree_run_id','replay_generation','source_epoch')
FIELDS=set(ORIGIN+TARGET+('native_seq','source_seq'))


def validate_mapping(row):
    if not isinstance(row,dict) or set(row)!=FIELDS:raise ValueError('source_mapping_fields')
    for k in FIELDS:
        if k in ('epoch','native_seq','source_seq','replay_generation','source_epoch'):
            if type(row[k]) is not int or row[k]<0:raise ValueError('source_mapping_invalid_'+k)
        elif not isinstance(row[k],str) or not row[k] or len(row[k])>256:raise ValueError('source_mapping_invalid_'+k)


class NativeSourceMap:
    """Internal immutable journal. Untrusted clients must never register mappings."""
    def __init__(self,store):
        self.store=store
        with store.lock,store.db:
            store.db.executescript('''CREATE TABLE IF NOT EXISTS native_source_map (
              origin TEXT NOT NULL,native_seq INTEGER NOT NULL,body TEXT NOT NULL,
              target TEXT NOT NULL,source_seq INTEGER NOT NULL,
              PRIMARY KEY(origin,native_seq),UNIQUE(target,source_seq));
              CREATE TABLE IF NOT EXISTS native_delivery_events (
              origin TEXT NOT NULL,delivery TEXT NOT NULL,kind TEXT NOT NULL,
              native_seq INTEGER NOT NULL,body TEXT NOT NULL,
              PRIMARY KEY(origin,delivery,kind));''')

    @staticmethod
    def origin(row):
        value={k:row[k] for k in ORIGIN}
        # Source namespace is bound to the task run; epoch prevents restart reuse.
        return digest(value)

    @contextmanager
    def _write(self):
        # RLock only serializes this process. Reserve SQLite's writer before
        # inspecting namespaces/order so another connection cannot race checks.
        with self.store.lock:
            db=self.store.db
            if db.in_transaction:raise ValueError('source_mapping_requires_own_transaction')
            db.execute('BEGIN IMMEDIATE')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def bind(self,row):
        validate_mapping(row);origin=self.origin(row);target=digest({k:row[k] for k in TARGET})
        with self._write() as db:
            prior=db.execute('SELECT body FROM native_source_map WHERE origin=? LIMIT 1',(origin,)).fetchone()
            if prior and any(json.loads(prior[0])[k]!=row[k] for k in TARGET):raise ValueError('source_mapping_run_namespace_conflict')
            prior=db.execute('SELECT body FROM native_source_map WHERE origin=? AND native_seq=?',(origin,row['native_seq'])).fetchone()
            if prior:
                if json.loads(prior[0])!=row:raise ValueError('source_mapping_immutable_conflict')
                return row.copy()
            prior=db.execute('SELECT body FROM native_source_map WHERE target=? LIMIT 1',(target,)).fetchone()
            if prior and self.origin(json.loads(prior[0]))!=origin:raise ValueError('source_mapping_target_namespace_conflict')
            # Both domains must preserve event order, never nearest-time mapping.
            lower=db.execute('SELECT source_seq FROM native_source_map WHERE origin=? AND native_seq<? ORDER BY native_seq DESC LIMIT 1',(origin,row['native_seq'])).fetchone()
            upper=db.execute('SELECT source_seq FROM native_source_map WHERE origin=? AND native_seq>? ORDER BY native_seq ASC LIMIT 1',(origin,row['native_seq'])).fetchone()
            if lower and lower[0]>=row['source_seq'] or upper and upper[0]<=row['source_seq']:raise ValueError('source_mapping_non_monotonic')
            db.execute('INSERT INTO native_source_map VALUES (?,?,?,?,?)',(origin,row['native_seq'],wire(row),target,row['source_seq']))
        return row.copy()

    def event(self,mapping,delivery_id,kind):
        validate_mapping(mapping)
        if kind not in ('consumed','reply_completed'):raise ValueError('unsupported_correlated_event')
        if not isinstance(delivery_id,str) or not 1<=len(delivery_id)<=256:raise ValueError('delivery_id_required')
        origin=self.origin(mapping)
        with self._write() as db:
            row=db.execute('SELECT body FROM native_source_map WHERE origin=? AND native_seq=?',(origin,mapping['native_seq'])).fetchone()
            if not row or json.loads(row[0])!=mapping:raise ValueError('registered_exact_source_mapping_required')
            prior=db.execute('SELECT body FROM native_delivery_events WHERE origin=? AND delivery=? AND kind=?',(origin,delivery_id,kind)).fetchone()
            if prior:
                if json.loads(prior[0])!=mapping:raise ValueError('delivery_event_immutable_conflict')
                return
            other='consumed' if kind=='reply_completed' else 'reply_completed'
            otherrow=db.execute('SELECT native_seq FROM native_delivery_events WHERE origin=? AND delivery=? AND kind=?',(origin,delivery_id,other)).fetchone()
            if otherrow and ((kind=='reply_completed' and mapping['native_seq']<=otherrow[0]) or (kind=='consumed' and mapping['native_seq']>=otherrow[0])):raise ValueError('delivery_event_order_conflict')
            db.execute('INSERT INTO native_delivery_events VALUES (?,?,?,?,?)',(origin,delivery_id,kind,mapping['native_seq'],wire(mapping)))

    def receipt(self,origin,delivery_id,snapshot=None):
        key=self.origin(origin)
        with self.store.lock:
            rows=self.store.db.execute('SELECT kind,body FROM native_delivery_events WHERE origin=? AND delivery=?',(key,delivery_id)).fetchall()
        events={k:json.loads(b) for k,b in rows};reply=events.get('reply_completed')
        complete=bool(reply and events.get('consumed'))
        updated=False
        if complete and snapshot is not None:
            ident=snapshot['identity']
            updated=(snapshot['scope_id']==reply['scope_id'] and all(ident[k]==reply[k] for k in TARGET if k!='scope_id')
                     and ident['semantic_seq']>=reply['source_seq'])
        return dict(consumed=bool(events.get('consumed')),replied='confirmed' if complete else 'unconfirmed',
                    reply_source_seq=reply['source_seq'] if complete else None,
                    tree_updated='confirmed' if updated else 'unconfirmed')

