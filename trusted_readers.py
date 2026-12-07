"""Server-configured read-only semantic sources. No HTTP path registration."""
import copy
import hashlib
import hmac
import json
import re
import sqlite3
import threading
from types import SimpleNamespace
from pathlib import Path
from distiller.signals import digest
from continuation_build import _no_links
from translator.reader_key import load_reader_key
from translator.brief_preview import compile_brief
from translator.brief_budget import budget_brief,validate_bound_brief
from translator.continuation_contract import resolve_restore


class BranchConflict(ValueError):pass


class TrustedReaders:
    def __init__(self,store,sources=None):
        self.store=store;self.sources={}
        for key,entry in (sources or {}).items():self.register(key,**entry)

    def register(self,source_id,snapshot_db_path,parent_task_id=None,parent_workspace=None,checkpoint_bindings=None,native_binding=None,scope_id=None):
        if not isinstance(source_id,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,80}',source_id) is None:raise ValueError('invalid_trusted_source_id')
        p=Path(snapshot_db_path).absolute();_no_links(p)
        if not p.is_file():raise ValueError('trusted_snapshot_database_missing')
        key=load_reader_key(p,create=False)
        entry=dict(snapshot_db_path=str(p.resolve()),parent_task_id=parent_task_id,parent_workspace=parent_workspace,
            checkpoint_bindings=copy.deepcopy(checkpoint_bindings or {}),native_binding=copy.deepcopy(native_binding),scope_id=scope_id)
        if source_id in self.sources and self.sources[source_id]!=entry:raise ValueError('trusted_source_id_collision')
        self.sources[source_id]=entry
        return source_id

    def _open(self,source_id):
        if source_id not in self.sources:raise BranchConflict('trusted_reader_source_not_registered')
        source=self.sources[source_id];path=Path(source['snapshot_db_path']);_no_links(path)
        key=load_reader_key(path,create=False)
        db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)
        try:
            db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
            row=db.execute('SELECT key_sha256 FROM reader_export_identity WHERE id=1').fetchone()
            if not row or not hmac.compare_digest(row[0],hashlib.sha256(key).hexdigest()):raise BranchConflict('reader_key_identity_mismatch')
        except BaseException:db.close();raise
        return source,db,key

    @staticmethod
    def _checked(row,kind):
        if not row:raise BranchConflict(kind+'_missing')
        value=json.loads(row[0])
        if digest(value)!=row[1]:raise BranchConflict(kind+'_integrity_error')
        return value

    def sources_view(self):
        result=[]
        for sid in sorted(self.sources):
            try:
                source,db,key=self._open(sid)
                try:
                    rows=db.execute('SELECT body FROM reader_anchors WHERE (? IS NULL OR scope=?) ORDER BY rowid DESC LIMIT 100',(source.get('scope_id'),source.get('scope_id'))).fetchall()
                    anchors=[json.loads(r[0]) for r in rows]
                    result.append(dict(source_id=sid,available=True,anchors=[dict(anchor_id=a['anchor_id'],node_id=a['node_id'],
                        snapshot_seq=a['snapshot_seq'],snapshot_id=a['snapshot_id'],scope_id=a['scope_id'],
                        l2_candidate=a['anchor_id'] in source['checkpoint_bindings']) for a in anchors]))
                finally:db.close()
            except (ValueError,OSError,sqlite3.Error):result.append(dict(source_id=sid,available=False,anchors=[],reason='source_unavailable_reopen_reader_or_check_private_key'))
        return dict(sources=result,registration='server_configuration_only',model_calls=0)

    def read(self,source_id,anchor_id,guidance='',include_postscript=False,postscript_snapshot_id=None,mode='L1_context_only',max_characters=16000):
        if mode not in ('L1_context_only','L2_workspace_restorable'):raise BranchConflict('invalid_restore_mode')
        source,db,key=self._open(source_id)
        try:
            row=db.execute('SELECT body FROM reader_anchors WHERE id=?',(anchor_id,)).fetchone()
            if not row:raise BranchConflict('trusted_anchor_missing')
            anchor=json.loads(row[0])
            if source.get('scope_id') and anchor['scope_id']!=source['scope_id']:raise BranchConflict('trusted_anchor_scope_mismatch')
            snap=self._checked(db.execute('SELECT body,hash FROM snapshots WHERE id=? AND scope=?',(anchor['snapshot_id'],anchor['scope_id'])).fetchone(),'snapshot')
            facts=self._checked(db.execute("SELECT body,hash FROM reader_facts WHERE snapshot_id=? AND revision='reader-facts/v1'",(anchor['snapshot_id'],)).fetchone(),'trusted_reader_facts')
            post=None
            if include_postscript:
                if not postscript_snapshot_id:raise BranchConflict('explicit_postscript_snapshot_required')
                post=self._checked(db.execute('SELECT body,hash FROM snapshots WHERE id=? AND scope=?',(postscript_snapshot_id,anchor['scope_id'])).fetchone(),'postscript_snapshot')
            elif postscript_snapshot_id:raise BranchConflict('postscript_not_selected')
            binding=source['checkpoint_bindings'].get(anchor_id) if mode=='L2_workspace_restorable' else None
            restoration=resolve_restore(anchor,binding,self.store if binding else None)
            if mode=='L2_workspace_restorable' and restoration['restore_level']!=mode:raise BranchConflict('exact_verified_checkpoint_required')
            if binding and source['parent_task_id']!=binding.get('parent_task_id'):raise BranchConflict('checkpoint_parent_source_mismatch')
            if type(max_characters) is not int or not 2000<=max_characters<=16000:raise BranchConflict('brief_budget_invalid')
            result=compile_brief(anchor,snap,facts,guidance,post,finalize=False,max_characters=max_characters,checkpoint_binding=binding,bridge_store=self.store if binding else None)
            from offline_trace.dataset import Redactor
            from distiller.privacy import discover,redact_export
            redactor=Redactor(key);discover(redactor,result);result=redact_export(redactor,result)
            result['privacy']='known_labeled_patterns_redacted_not_guaranteed_complete';brief=budget_brief(result)
            return dict(brief=brief,snapshot=snap,facts=facts,source=copy.deepcopy(source),anchor=anchor)
        finally:db.close()

    def rebuild(self,body):
        result=self.read(body['source_id'],body['anchor_id'],body.get('guidance',''),body.get('include_postscript',False),body.get('postscript_snapshot_id'),body.get('mode','L1_context_only'))
        try:validate_bound_brief(result['brief'],body['expected_brief_digest'],body['expected_binding_digest'])
        except ValueError as e:raise BranchConflict(str(e)) from None
        return result

    def reader_view(self,source_id,path,build):
        from translator.persisted_reader import read_registered
        return read_registered(self,source_id,path,build)

    def bind_verification(self,source_id,snapshot_id,run_id,bridge_to_source):
        # Internal adapter API only. Browser registration and clock-neighbor matching remain forbidden.
        source,db,key=self._open(source_id)
        try:
            snapshot=self._checked(db.execute('SELECT body,hash FROM snapshots WHERE id=?',(snapshot_id,)).fetchone(),'verification_snapshot')
            return self.store.tasks.frozen_verification.bind(source_id,source,snapshot,run_id,bridge_to_source)
        finally:db.close()

    def reader_links(self,task_id,build):
        self.store.tasks.task(task_id)
        links=[]
        for sid,s in sorted(self.sources.items()):
            if s.get('parent_task_id')!=task_id and (s.get('native_binding') or {}).get('task_id')!=task_id:continue
            try:
                view=self.reader_view(sid,'/api/reader/step4/view',build)
                links.append(dict(source_id=sid,url='/reader?source='+sid,available=True,study_eligibility=view['study_eligibility']))
            except (ValueError,RuntimeError,KeyError,OSError,sqlite3.Error):
                links.append(dict(source_id=sid,url='/reader?source='+sid,available=False,reason='trusted_reader_unavailable'))
        return dict(task_id=task_id,links=links,model_calls=0,notice='registered_readonly_sources_only')

    def receipt_for(self,task,h,run,delivery):
        from translator.source_map import NativeSourceMap
        origin=dict(external_session_id=h['external_session_id'],task_id=task['task_id'],run_id=run['run_id'],epoch=run['epoch'])
        unknown=dict(consumed=False,replied='unconfirmed',tree_updated='unconfirmed',reply_source_seq=None)
        if not delivery:return unknown
        for sid,entry in self.sources.items():
            if entry.get('native_binding')!=origin:continue
            db=None
            try:
                _,db,key=self._open(sid)
                obj=NativeSourceMap.__new__(NativeSourceMap);obj.store=SimpleNamespace(lock=threading.RLock(),db=db)
                event=db.execute("SELECT body FROM native_delivery_events WHERE origin=? AND delivery=? AND kind='reply_completed'",(obj.origin(origin),delivery['delivery_id'])).fetchone()
                snapshot=None
                if event:
                    mapping=json.loads(event[0])
                    row=db.execute('SELECT body,hash FROM snapshots WHERE scope=? ORDER BY seq DESC LIMIT 1',(mapping['scope_id'],)).fetchone()
                    if row:snapshot=self._checked(row,'receipt_snapshot')
                return obj.receipt(origin,delivery['delivery_id'],snapshot)
            except (ValueError,KeyError,OSError,sqlite3.Error):return unknown
            finally:
                if db:db.close()
        return unknown
