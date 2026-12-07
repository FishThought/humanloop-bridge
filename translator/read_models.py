# coding: utf-8
"""Local-only services. Failed derived views never retry a translator call."""
import secrets
import hashlib
import hmac
from .fact_store import FactStore
from .usage_ledger import UsageLedger
from .anchors import AnchorStore
from .search import SearchIndex
from .dashboard import project_dashboard
from .brief_preview import compile_brief
from .eval_suite import evaluate
from .storyline import compile_storyline


class ReaderServices:
    def __init__(self,run,existing_key=False):
        self.run=run;self.store=run.snapshot_store;self.ready=set()
        if self.store.path:
            from .reader_key import load_reader_key
            with self.store.lock:
                prior=self.store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reader_facts'").fetchone()
                has_facts=bool(prior and self.store.db.execute('SELECT 1 FROM reader_facts LIMIT 1').fetchone())
                identity_table=self.store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reader_export_identity'").fetchone()
                old=self.store.db.execute('SELECT key_sha256 FROM reader_export_identity WHERE id=1').fetchone() if identity_table else None
                key=load_reader_key(self.store.path,create=not existing_key and not has_facts and not old)
                self.store.db.execute('CREATE TABLE IF NOT EXISTS reader_export_identity (id INTEGER PRIMARY KEY CHECK(id=1), key_sha256 TEXT NOT NULL)')
                fingerprint=hashlib.sha256(key).hexdigest()
                if old and not hmac.compare_digest(old[0],fingerprint):raise ValueError('reader_key_identity_mismatch')
                self.store.db.execute('INSERT OR IGNORE INTO reader_export_identity VALUES (1,?)',(fingerprint,));self.store.db.commit()
        else:key=secrets.token_bytes(32)
        self.facts=FactStore(self.store,run.source,key);self.usage=UsageLedger(self.store)
        self.anchors=AnchorStore(self.store);self.search=SearchIndex(self.store)

    def on_snapshot(self,snapshot_id):
        snapshot=self.store.get(snapshot_id);facts=self.facts.get(snapshot)
        if snapshot_id not in self.ready:self.search.index(snapshot,facts);self.ready.add(snapshot_id)
        return facts

    def formal_report(self,snapshot):
        provider=getattr(self.run,'formal_verification_provider',None)
        return provider(snapshot) if provider else None

    def step4(self,snapshot):
        from .step4 import project_step4
        return project_step4(snapshot,self.on_snapshot(snapshot['snapshot_id']),self.formal_report(snapshot))

    def dashboard(self,snapshot):
        from .step4 import legacy_verification
        value=project_dashboard(snapshot,self.on_snapshot(snapshot['snapshot_id']))
        value['acceptance']=legacy_verification(self.step4(snapshot)['verification_view'])
        return value

    def storyline(self,snapshot):return self.step4(snapshot)['views']['storyline']

    def brief(self,anchor,snapshot,new_guidance='',postscript=None,checkpoint_binding=None,bridge_store=None):
        result=compile_brief(anchor,snapshot,self.on_snapshot(snapshot['snapshot_id']),new_guidance,postscript,finalize=False,
                             checkpoint_binding=checkpoint_binding,bridge_store=bridge_store)
        from offline_trace.dataset import Redactor
        from distiller.privacy import discover,redact_export
        redactor=Redactor(self.facts.key);discover(redactor,result);result=redact_export(redactor,result)
        result['privacy']='known_labeled_patterns_redacted_not_guaranteed_complete'
        from .brief_budget import budget_brief
        return budget_brief(result)

    def rebuild_bound_brief(self,anchor_id,scope_id,expected_digest,expected_binding_digest,
                            new_guidance='',postscript_id=None,checkpoint_binding=None,bridge_store=None):
        """Internal B prerequisite, not a public launch endpoint or caller key path."""
        from .reader_key import load_reader_key
        from .brief_budget import validate_bound_brief
        key=load_reader_key(self.store.path,create=False)
        if not hmac.compare_digest(key,self.facts.key):raise ValueError('reader_key_identity_mismatch')
        anchor=self.anchors.get(anchor_id,scope_id);snapshot=self.store.get(anchor['snapshot_id'])
        postscript=self.store.get(postscript_id) if postscript_id is not None else None
        result=self.brief(anchor,snapshot,new_guidance,postscript,checkpoint_binding,bridge_store)
        validate_bound_brief(result,expected_digest,expected_binding_digest)
        return result

    def metrics(self,snapshot,records=None):
        seq=snapshot['identity']['semantic_seq'];generation=snapshot['identity']['replay_generation']
        rows=[r for r in (self.run.records if records is None else records) if r.get('replay_generation',0)==generation and r.get('packet',{}).get('identity',{}).get('through_seq',2**62)<=seq]
        return evaluate(rows)
