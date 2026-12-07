"""Immutable inputs for advisory previews; no tool execution or worker delivery."""
import copy
import json
import os
from pathlib import Path
import stat
import sqlite3
import time
import uuid
from contracts import ContractError, digest, gate_version, safe_path, wire


class DecisionContexts:
    TTL=120

    def __init__(self,runtime):
        self.rt=runtime
        self.readers=None
        runtime.db.executescript('''
        CREATE TABLE IF NOT EXISTS decision_contexts(id TEXT PRIMARY KEY,task TEXT NOT NULL,fingerprint TEXT NOT NULL,data TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS decision_context_fingerprint ON decision_contexts(task,fingerprint);
        ''')

    def binding(self,tid):
        rt=self.rt
        with rt.store.lock:
            t,h,r=rt.controls.active(tid)
            w=rt.store.planning.get(tid)
            return dict(task_id=tid,run_id=r['run_id'],epoch=r['epoch'],binding_revision=h['binding_revision'],
                        plan_revision=w['revision'],contract_version=rt.contracts.current(tid)['version'],
                        gate_revision=gate_version(t),native_cut=rt.store.get_session(tid)['next_seq']-1,
                        evidence_revision=t.get('evidence_revision',0),workspace_dir=h.get('workspace_dir'))

    def sources(self,tid):
        self.rt.task(tid)
        if not self.readers:return dict(sources=[],fallback='live_context_without_semantic_anchor')
        allowed={sid for sid,s in self.readers.sources.items() if s.get('parent_task_id')==tid or (s.get('native_binding') or {}).get('task_id')==tid}
        result=self.readers.sources_view()
        return dict(sources=[s for s in result['sources'] if s['source_id'] in allowed],fallback='live_context_without_semantic_anchor')

    def workspace(self,root,priority=()):
        from store import DEFAULT_SKIP_DIRS
        if not isinstance(root,(str,Path)) or not Path(root).is_dir():raise ContractError('decision.workspace_unavailable',409)
        root=Path(root).absolute()
        safe_path(root,'.')
        entries=[];files=[];truncated=False;issues=[];folders=0
        # Bound enumeration and content reads independently; no files or blobs are written.
        pending=[root]
        while pending:
            directory=pending.pop();folders+=1
            if folders>128:truncated=True;break
            try:
                safe_path(root,str(directory))
                with os.scandir(str(directory)) as it:
                    local=[]
                    for index,x in enumerate(it):
                        if index>=512:truncated=True;break
                        local.append(x.name)
                safe_path(root,str(directory))
            except (OSError,ValueError):
                issues.append('directory_unavailable');continue
            for name in sorted(local):
                if len(entries)>=256:truncated=True;break
                p=directory/name;relative=p.relative_to(root).as_posix()
                if name in DEFAULT_SKIP_DIRS:continue
                if p.absolute()==self.rt.store.data_dir.absolute():continue
                try:
                    s=os.lstat(str(p))
                    linked=stat.S_ISLNK(s.st_mode) or bool(getattr(s,'st_file_attributes',0)&0x400)
                    kind='link_not_followed' if linked else 'directory' if stat.S_ISDIR(s.st_mode) else 'file' if stat.S_ISREG(s.st_mode) else 'other'
                    entries.append(dict(path=relative,kind=kind,size=s.st_size,mtime_ns=s.st_mtime_ns))
                    if linked:issues.append('links_excluded')
                    elif kind=='directory':pending.append(p)
                    elif kind=='file':files.append(relative)
                except OSError:issues.append('entry_unavailable')
            if len(entries)>=256:break
        selected=[]
        for p in list(priority)+sorted(files):
            try:
                rel=Path(safe_path(root,p)).relative_to(root).as_posix()
                if rel in files and rel not in selected:selected.append(rel)
            except (ValueError,TypeError):continue
            if len(selected)==32:break
        snap=self.rt.store.capture_workspace_snapshot(root,relative_paths=selected,persist_blobs=False)
        complete=not truncated and len(files)<=32 and not issues and len(snap['files'])==len(files) and snap['quality']['capture_consistency']=='matched_two_passes'
        value=dict(entries=sorted(entries,key=lambda x:x['path']),artifact_versions=snap['files'],
                   scope=dict(max_entries=256,max_hashed_files=32,enumeration_truncated=truncated,
                              completeness='complete_declared_scope' if complete else 'partial_declared_scope',
                              excluded_directories=sorted(DEFAULT_SKIP_DIRS),issues=sorted(set(issues)),
                              external_writers='not_proven_quiescent'))
        value['fingerprint']=digest(value)
        return value

    def history(self,tid,selection):
        rt=self.rt
        if selection is not None:
            if not isinstance(selection,dict) or set(selection)!={'source_id','anchor_id'}:
                raise ContractError('decision.anchor_selection_invalid')
            if any(not isinstance(selection[k],str) or not 1<=len(selection[k])<=256 for k in selection):
                raise ContractError('decision.anchor_selection_invalid')
            if not self.readers:raise ContractError('decision.trusted_reader_unavailable',409)
            sid=selection['source_id']
            source=self.readers.sources.get(sid)
            if not source or source.get('parent_task_id')!=tid and (source.get('native_binding') or {}).get('task_id')!=tid:
                raise ContractError('decision.anchor_not_bound_to_task',409)
            # Freshly compile at this budget: never recompact already indexed records.
            material=self.readers.read(sid,selection['anchor_id'],max_characters=7000)
            brief=material['brief']
            if not brief['budget']['start_allowed']:raise ContractError('decision.brief_essential_budget_exceeded',413)
            return dict(mode='anchored_history_plus_current_observations',anchor=material['anchor'],
                        source_id=sid,brief_digest=brief['brief_digest'],binding_digest=brief['binding_digest'],
                        sections=brief['sections'],overflow_index=brief.get('overflow_index',{}),
                        evidence_refs=brief['evidence_refs'],restoration=brief['restoration'],
                        notice='history_is_not_current_disk; advisory_only; no_restore_or_session_fork')
        with rt.store.lock:
            t=rt.task(tid);w=rt.store.planning.get(tid)
            rows=rt.db.execute('SELECT id,data FROM calls WHERE task=? ORDER BY rowid DESC LIMIT 12',(tid,)).fetchall()
            calls=[dict(call_id=x['id'],**json.loads(x['data'])) for x in rows]
            refs=['call:'+x['call_id'] for x in calls]
            observations=[dict(ref='call:'+x['call_id'],tool=x['tool_name'],done=x['done'],paths=x.get('tool_input',{}),
                               result_recorded='result' in x,unconfirmed_inflight=x.get('unconfirmed_inflight',False)) for x in calls]
            sections=[dict(title='目标与契约',content=dict(objective=t['objective'],contract=rt.contracts.current(tid))),
                      dict(title='已实证推进',content=dict(approved_plan_revision=w['approved_revision'],goal_acceptance='not_inferred_from_plan',observations=observations)),
                      dict(title='锚点前已证实死路',content=dict(status='not_recorded_without_bound_semantic_anchor',items=[])),
                      dict(title='未验改动与未解报错',content=dict(observed_paths=[x.get('tool_input',{}) for x in calls],completeness='bounded_calls_not_full_error_or_diff_history')),
                      dict(title='用户新指导',content='provided_separately_in_decision_context'),
                      dict(title='工作区状态',content=dict(restore_level='L1_context_only',disk_snapshot_available=False,workspace='current_observation_not_historical_restore'))]
            return dict(mode='live_context_without_semantic_anchor',anchor=None,source_id=None,sections=sections,evidence_refs=refs,
                        overflow_index={},notice='no_AnchorRef_fabricated; not_a_semantic_tree_reconstruction')

    def prepare(self,tid,body):
        fields={'request_id','run_id','epoch','binding_revision','recorded_only','guidance','anchor_selection'}
        if not isinstance(body,dict) or set(body)-fields:raise ContractError('decision.unknown_fields')
        text=body.get('guidance')
        if not isinstance(text,str) or not text.strip() or len(text)>8000:raise ContractError('decision.guidance_required')
        rt=self.rt;intent=dict(task=tid,body=body);request=body.get('request_id')
        if not isinstance(request,str) or not 1<=len(request)<=128:raise ContractError('request_id_required')
        with rt.tx():
            prior=rt.replay('decision:'+request,intent)
            if prior:
                self.assert_current(tid,prior['context']['context_id'],check_workspace=False)
                return prior
            rt.controls.fence(tid,body)
            binding=self.binding(tid)
            contract=rt.contracts.current(tid)
        history=self.history(tid,body.get('anchor_selection'))
        priority=[p for x in contract['items'] for p in x['scope']]
        workspace=self.workspace(binding['workspace_dir'],priority)
        workspace_view=dict(entries=[{k:x[k] for k in ('path','kind')} for x in workspace['entries'][:96]],
                            artifact_versions=workspace['artifact_versions'],fingerprint=workspace['fingerprint'],
                            scope=dict(workspace['scope'],model_tree_entries_omitted=max(0,len(workspace['entries'])-96)))
        material=dict(schema_revision=1,simulation_kind='advisory_preview',identity={k:v for k,v in binding.items() if k!='workspace_dir'},
                      guidance=text,contract=contract,history=history,workspace=workspace_view,
                      known_paths=sorted(workspace['artifact_versions']),evidence_refs=history['evidence_refs'])
        fingerprint=digest(material)
        # Redaction is export preparation; local audit may be written, workspace never is.
        exported=rt.assistant.redact(material)
        if len(wire(exported).encode())>31000:raise ContractError('decision.input_budget_exceeded',413)
        with rt.tx():
            rt.controls.fence(tid,body)
            if self.binding(tid)!=binding:raise ContractError('decision.changed_during_capture',409)
            prior=rt.replay('decision:'+request,intent)
            if prior:return prior
            row=rt.db.execute('SELECT data FROM decision_contexts WHERE task=? AND fingerprint=? ORDER BY rowid DESC LIMIT 1',(tid,fingerprint)).fetchone()
            value=json.loads(row['data']) if row else None
            if value is None or value['expires_at']<=time.time():
                now=time.time();context_id=digest(dict(fingerprint=fingerprint,nonce=uuid.uuid4().hex))
                exported['context_id']=context_id
                value=dict(context_id=context_id,task_id=tid,created_at=now,expires_at=now+self.TTL,fingerprint=fingerprint,
                           binding=binding,anchor_selection=body.get('anchor_selection'),history_digest=digest(history),
                           workspace_fingerprint=workspace['fingerprint'],workspace_priority=priority,model_input=exported,
                           schema_revision=1,simulation_kind='advisory_preview')
                rt.db.execute('INSERT INTO decision_contexts VALUES (?,?,?,?)',(context_id,tid,fingerprint,wire(value)))
            result=dict(context=self.public(value),creates_delivery=False,workspace_written=False,model_calls=0)
            rt.remember('decision:'+request,intent,result)
            return result

    def load(self,tid,cid):
        with self.rt.store.lock:
            row=self.rt.db.execute('SELECT data FROM decision_contexts WHERE id=? AND task=?',(cid,tid)).fetchone()
            if not row:raise ContractError('decision.context_unknown',404)
            return json.loads(row['data'])

    def public(self,value):
        result={k:v for k,v in value.items() if k not in ('binding','workspace_priority','history_digest')}
        return result

    def assert_current(self,tid,cid,check_workspace=True):
        value=self.load(tid,cid)
        if value['expires_at']<=time.time():raise ContractError('decision.expired',409)
        if self.binding(tid)!=value['binding']:raise ContractError('decision.run_plan_contract_or_source_changed',409)
        if check_workspace and value['anchor_selection'] is not None and digest(self.history(tid,value['anchor_selection']))!=value['history_digest']:
            raise ContractError('decision.anchor_changed',409)
        if check_workspace:
            current=self.workspace(value['binding']['workspace_dir'],value['workspace_priority'])
            if current['fingerprint']!=value['workspace_fingerprint']:raise ContractError('decision.workspace_changed',409)
        return value

    def status(self,tid,cid):
        try:
            value=self.assert_current(tid,cid)
            return dict(current=True,expires_at=value['expires_at'],reason=None,simulation_kind='advisory_preview')
        except (ValueError,KeyError,OSError,sqlite3.Error) as exc:
            return dict(current=False,reason=str(exc) if isinstance(exc,ContractError) else 'decision.source_unavailable',simulation_kind='advisory_preview')

    def validate_output(self,job,output):
        fields={'context_id','simulation_kind','predictions','assumptions','uncovered'}
        if not isinstance(output,dict) or set(output)!=fields or output['context_id']!=job['context_id'] or output['simulation_kind']!='advisory_preview':
            raise ContractError('preview.output.context_or_fields')
        refs=job['input']['evidence_refs']
        for name,limit in (('predictions',5),('assumptions',6),('uncovered',6)):
            values=output[name]
            if not isinstance(values,list) or len(values)>limit:raise ContractError('preview.output.'+name+'.limit')
            required={'step','action','paths','contract_effect','evidence_refs','uncertainty'} if name=='predictions' else {'text','evidence_refs','uncertainty'}
            for index,value in enumerate(values):
                if not isinstance(value,dict) or set(value)!=required:raise ContractError('preview.output.'+name+'.fields')
                text=value['action'] if name=='predictions' else value['text']
                if not isinstance(text,str) or not 1<=len(text)<=1000 or not isinstance(value['uncertainty'],str) or len(value['uncertainty'])>1000:
                    raise ContractError('preview.output.text.invalid')
                if not isinstance(value['evidence_refs'],list) or len(value['evidence_refs'])>8 or any(r not in refs for r in value['evidence_refs']):
                    raise ContractError('preview.output.invalid_refs')
                if name=='predictions':
                    if type(value['step']) is not int or value['step']!=index+1 or value['contract_effect'] not in ('none_observed','possible_conflict','unknown'):
                        raise ContractError('preview.output.step_or_contract_effect')
                    if not isinstance(value['paths'],list) or len(value['paths'])>8:raise ContractError('preview.output.paths.invalid')
                    for path in value['paths']:
                        if not isinstance(path,str) or not 1<=len(path)<=256 or path.startswith(('/','\\')) or '\0' in path or Path(path).is_absolute() or '..' in Path(path.replace('\\','/')).parts or ':' in path:
                            raise ContractError('preview.output.unsafe_proposed_path')
        if not any(output[k] for k in ('predictions','assumptions','uncovered')):raise ContractError('preview.output.empty')
        if len(output['predictions'])<3 and not output['uncovered']:raise ContractError('preview.output.abstention_reason_required')
        result=copy.deepcopy(output)
        result.update(authority='prediction_not_execution_evidence',creates_delivery=False,workspace_written=False,
                      limitations=['tool_execution_disabled','external_side_effects_not_simulated','no_automatic_guidance_or_branch_start'])
        return result
