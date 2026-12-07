# coding: utf-8
"""Full-prefix, private work facts. Sidecars never enter translator memory."""
import copy
import json
import re
import threading
from distiller.core import Distiller
from distiller.packet import _refs
from distiller.privacy import discover,redact_export
from distiller.signals import digest,wire
from .snapshots import SnapshotError

REVISION='reader-facts/v1'


class FactStore:
    def __init__(self,store,source,key):
        self.derive_lock=threading.RLock();self.store=store;self.source=source;self.key=key;self.engine=None;self.cursor=source.first-1
        with store.lock,store.db:
            store.db.execute('CREATE TABLE IF NOT EXISTS reader_facts (snapshot_id TEXT NOT NULL, revision TEXT NOT NULL, body TEXT NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(snapshot_id,revision))')

    def _advance(self,seq):
        if seq<self.source.first-1 or seq>self.source.last:raise SnapshotError('fact_prefix_outside_source')
        if self.engine is None or seq<self.cursor:
            self.engine=Distiller(redaction_key=self.key);self.cursor=self.source.first-1
        for row in self.source.rows[self.cursor-self.source.first+1:seq-self.source.first+1]:self.engine.ingest(row)
        self.cursor=seq

    def get(self,snapshot):
        store=self.store;sid=snapshot['snapshot_id']
        with self.derive_lock:
            with store.lock:
                row=store.db.execute('SELECT body,hash FROM reader_facts WHERE snapshot_id=? AND revision=?',(sid,REVISION)).fetchone()
            if row:
                value=json.loads(row[0])
                if digest(value)!=row[1]:raise SnapshotError('fact_integrity_error')
                return value
            seq=snapshot['identity']['semantic_seq'];self._advance(seq);e=self.engine
            issues=[]
            for i in e.issues.values():
                if i['state']!='unresolved':continue
                obs=i['observations'][-1]
                issues.append(dict(id=i['id'],seq=obs['seq'],target=i['target'],occurrences=len(i['observations']),
                    diagnostic='\n'.join(x['text'] for x in obs.get('diagnostic_examples',[]))[:1200],http=obs.get('http_trajectory',[]),
                    source_refs=list(dict.fromkeys(i['source_refs'])),state='unresolved_observation_not_goal_verdict'))
            artifacts=[]
            for c in e.unverified_changes.values():
                artifacts.append(dict(path=c['path'],seq=c['seq'],source_refs=c['source_refs'],execution_state='observed_native_diff',
                    verification_state='unverified',content_sha256=None,version_kind='not_recorded',native_diff_sha256=digest(c['native'])))
            pending=[dict(call_id=a['call_id'],seq=a['call_seq'],source_refs=a['call_refs'],state='pending_result') for a in e.actions.values() if a['state']=='pending']
            outcomes=[]
            for a in e.actions.values():
                if a.get('facts') is not None:
                    f=a['facts'];outcomes.append(dict(seq=a['result_seq'],source_refs=a['result_refs'],execution=f['execution'],diagnostic_observed=f['observed_issue'],http_non_2xx=f['http_non_2xx_observed']))
            value=dict(schema_version=REVISION,snapshot_id=sid,through_seq=seq,source_request_hash=snapshot.get('request_hash'),
                native_todos=copy.deepcopy(e.todos),unresolved_issues=issues,artifacts=artifacts,pending_calls=pending,tool_outcomes=outcomes,
                verification_observations=copy.deepcopy(e.verified_facts),source_gaps=copy.deepcopy(e.gaps),
                completeness=dict(source_prefix_complete=self.source.first==0 and not e.gaps,prior_state_unknown=self.source.first!=0,
                                  todos_recorded=e.todos is not None,lists_truncated=False),provenance='deterministic_raw_prefix_not_current_disk',
                redaction='stable_private_reader_key_not_model_packet_key')
            if any(int(re.match(r'E(\d+):',ref)[1])>seq for ref in _refs(value) if re.match(r'E(\d+):',ref)):raise SnapshotError('future_fact_reference')
            discover(e.redactor,value);value=redact_export(e.redactor,value)
            with store.lock:
                store.db.execute('INSERT OR IGNORE INTO reader_facts VALUES (?,?,?,?)',(sid,REVISION,wire(value),digest(value)));store.db.commit()
            return value
