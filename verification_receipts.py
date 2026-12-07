"""Scoped pre/post file versions tied to one exact, observed native invocation."""
import json
import os
import re
import time
import uuid
from contracts import ContractError, digest, gate_version, safe_path, wire


def command_fingerprint(tool, args, cwd):
    return digest(dict(tool=tool,args=args,cwd=os.path.normcase(os.path.abspath(cwd))))


class VerificationReceipts:
    def __init__(self, runtime):
        self.rt=runtime
        runtime.db.executescript('''
        CREATE TABLE IF NOT EXISTS verification_tickets(id TEXT PRIMARY KEY, task TEXT, fingerprint TEXT, state TEXT, data TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS verification_pending ON verification_tickets(task,fingerprint) WHERE state='prepared';
        CREATE TABLE IF NOT EXISTS verification_receipts(id TEXT PRIMARY KEY, task TEXT, call_id TEXT UNIQUE, data TEXT NOT NULL);
        ''')

    def observe(self,tid,body):
        fields={'request_id','run_id','epoch','binding_revision','recorded_only','criterion_id','expected_contract_version'}
        if not isinstance(body,dict) or set(body)-fields:raise ContractError('verification.unknown_fields')
        rt=self.rt;intent=dict(task=tid,body=body);request=body.get('request_id')
        if not isinstance(request,str) or not request:raise ContractError('request_id_required')
        with rt.tx():
            prior=rt.replay('artifact-observe:'+request,intent)
            if prior:
                _,_,run=rt.controls.active(tid)
                if body.get('run_id')!=run['run_id'] or body.get('epoch')!=run['epoch']:raise ContractError('verification.stale_replayed_run',409)
                return prior
            t,h,r=rt.controls.fence(tid,body);c=rt.contracts.current(tid)
            if body.get('expected_contract_version')!=c['version']:raise ContractError('verification.contract_stale',409)
            item=next((x for x in c['items'] if x['criterion_id']==body.get('criterion_id')),None)
            if not item or not item['scope']:raise ContractError('verification.scoped_criterion_required')
            ticket=dict(paths=item['scope'],cwd=h['workspace_dir'])
            revision=t.get('evidence_revision',0)
        observed=self.capture(ticket)
        with rt.tx():
            prior=rt.replay('artifact-observe:'+request,intent)
            if prior:return prior
            current,h,current_run=rt.controls.fence(tid,body)
            if current.get('evidence_revision',0)!=revision or rt.contracts.current(tid)['version']!=c['version']:
                raise ContractError('verification.changed_during_capture',409)
            seq=rt.store.get_session(tid)['next_seq']-1
            receipt=dict(schema_revision=1,receipt_id='vr-'+uuid.uuid4().hex,kind='artifact_observation',ticket_id=None,
                         task_id=tid,run_id=r['run_id'],epoch=r['epoch'],call_id=None,criterion_id=item['criterion_id'],
                         criterion_definition_hash=item['definition_hash'],command_fingerprint=None,cwd=ticket['cwd'],parser_revision=None,
                         pre={},post=observed,started_seq=None,result_seq=None,captured_seq=seq,
                         execution_result={'exit_code':None,'passed':False},scope_quality={'complete':observed['complete']},
                         external_writers='not_proven_quiescent',write_revision=revision,evidence_refs=[],supports_criterion=False)
            receipt['receipt_hash']=digest(receipt)
            rt.db.execute('INSERT INTO verification_receipts VALUES (?,?,?,?)',(receipt['receipt_id'],tid,None,wire(receipt)))
            result=dict(receipt=receipt,proves_tested_version=False)
            rt.remember('artifact-observe:'+request,intent,result)
            return result

    def prepare(self,tid,body):
        allowed={'request_id','run_id','epoch','binding_revision','recorded_only','criterion_id','recipe_id','expected_contract_version'}
        if not isinstance(body,dict) or set(body)-allowed:raise ContractError('verification.unknown_fields')
        rt=self.rt;request=body.get('request_id')
        if not isinstance(request,str) or not request:raise ContractError('request_id_required')
        intent=dict(task=tid,body=body)
        with rt.tx():
            prior=rt.replay('verification:'+request,intent)
            if prior:
                _,_,run=rt.controls.active(tid)
                if body.get('run_id')!=run['run_id'] or body.get('epoch')!=run['epoch']:raise ContractError('verification.stale_replayed_run',409)
                return prior
            t,h,r=rt.controls.fence(tid,body)
            c=rt.contracts.current(tid)
            if c['status']!='confirmed' or body.get('expected_contract_version')!=c['version']:
                raise ContractError('verification.confirmed_contract_required',409)
            item=next((x for x in c['items'] if x['criterion_id']==body.get('criterion_id')),None)
            if not item or item['enforcement_support']!='receipt_required' or body.get('recipe_id')!='unittest_summary_v1':
                raise ContractError('verification.recipe_not_supported')
            # Server-owned recipe. The browser cannot supply shell or arbitrary file paths.
            tool,args='pwsh',{'command':'python -m unittest discover -s tests -v'}
            cwd=h['workspace_dir'];fingerprint=command_fingerprint(tool,args,cwd)
            now=time.time()
            for pending in rt.db.execute("SELECT id,data FROM verification_tickets WHERE task=? AND state='prepared'",(tid,)).fetchall():
                if json.loads(pending['data'])['expires_at']<now:
                    rt.db.execute("UPDATE verification_tickets SET state='expired' WHERE id=?",(pending['id'],))
            old=rt.db.execute("SELECT id FROM verification_tickets WHERE task=? AND fingerprint=? AND state='prepared'",(tid,fingerprint)).fetchone()
            if old:raise ContractError('verification.matching_ticket_pending',409)
            ticket=dict(schema_revision=1,ticket_id='vt-'+uuid.uuid4().hex,task_id=tid,run_id=r['run_id'],epoch=r['epoch'],
                        criterion_id=item['criterion_id'],criterion_definition_hash=item['definition_hash'],
                        gate_revision=gate_version(t),plan_revision=rt.store.planning.get(tid)['revision'],
                        paths=item['scope'],cwd=cwd,tool=tool,tool_input=args,command_fingerprint=fingerprint,
                        parser_revision='unittest-summary/v1',expires_at=now+120)
            rt.db.execute('INSERT INTO verification_tickets VALUES (?,?,?,?,?)',(ticket['ticket_id'],tid,fingerprint,'prepared',wire(ticket)))
            result=dict(ticket=ticket,executes_command=False)
            rt.remember('verification:'+request,intent,result)
            return result

    def capture(self, ticket, persist=True):
        rt=self.rt;paths=ticket['paths'];root=ticket['cwd']
        try:
            if len(paths)>32:raise ValueError('scope_count')
            relative=[os.path.relpath(safe_path(root,p),root).replace('\\','/') for p in paths]
            # Reuse the guarded content capture, but only within explicitly selected scope.
            snap=rt.store.capture_workspace_snapshot(root,relative_paths=relative,persist_blobs=persist)
            files={os.path.normcase(os.path.join(root,p)):x for p,x in snap.get('files',{}).items()}
            complete=all(p in files for p in paths) and sum(x['size'] for x in files.values())<=16*1024*1024
            return dict(artifact_versions=files,quality=snap.get('quality',{}),complete=complete and snap['quality']['capture_consistency']=='matched_two_passes')
        except (OSError,ValueError):
            return dict(artifact_versions={},quality={'capture_consistency':'unavailable'},complete=False)

    def before(self,host_key,call,body):
        rt=self.rt;cid=host_key+':'+call
        with rt.tx():
            row=rt.row('calls',cid)
            if not row:return
            d=json.loads(row['data'])
            if d.get('verification_ticket') or not d['pre']['allow'] or d.get('control'):return
            t=rt.task(row['task']);h=rt.data('hosts',host_key)
            if h.get('active_run_id')!=row['run']:return
            fp=command_fingerprint(body.get('tool_name'),body.get('tool_input'),h['workspace_dir'])
            rows=rt.db.execute("SELECT data FROM verification_tickets WHERE task=? AND fingerprint=? AND state='prepared'",(row['task'],fp)).fetchall()
            if len(rows)!=1:return
            ticket=json.loads(rows[0]['data'])
            w=rt.store.planning.get(row['task'])
            if (ticket['run_id'],ticket['epoch'],ticket['gate_revision'],ticket['plan_revision'])!=(row['run'],row['epoch'],gate_version(t),w['revision']) or ticket['expires_at']<time.time():return
            rt.db.execute("UPDATE verification_tickets SET state='capturing' WHERE id=?",(ticket['ticket_id'],))
            others=[json.loads(x['data']) for x in rt.db.execute('SELECT data FROM calls WHERE run=? AND id!=?',(row['run'],cid)).fetchall()]
            concurrent=any(not x['done'] and not x.get('control') for x in others)
            ticket.update(call_id=cid,started_seq=rt.store.get_session(row['task'])['next_seq']-1,
                          write_revision=t.get('evidence_revision',0),concurrent=concurrent)
            d['verification_ticket']=ticket;rt.put('calls',cid,d)
        snapshot=self.capture(ticket)
        with rt.tx():
            d=rt.data('calls',cid)
            ticket.update(pre=snapshot)
            d['verification_ticket']=ticket;rt.put('calls',cid,d)

    def finish(self,host_key,call):
        rt=self.rt;cid=host_key+':'+str(call)
        with rt.store.lock:
            row=rt.row('calls',cid)
            if not row:return
            d=json.loads(row['data']);ticket=d.get('verification_ticket')
            if not ticket or not d['done']:return
            if rt.db.execute('SELECT id FROM verification_receipts WHERE call_id=?',(cid,)).fetchone():return
        post=self.capture(ticket)
        with rt.tx():
            if rt.db.execute('SELECT id FROM verification_receipts WHERE call_id=?',(cid,)).fetchone():return
            t=rt.task(row['task']);pre=ticket.get('pre',{})
            raw=d.get('result')
            # Native structured exit status plus an actual unittest runner summary, not exit=0 alone.
            raw=raw if isinstance(raw,dict) else {}
            codes=[raw[k] for k in ('exit_code','exitCode') if k in raw]
            valid_codes=bool(codes) and all(type(v) is int and v==codes[0] for v in codes)
            exit_code=codes[0] if valid_codes else None
            texts=[raw[k] for k in ('output','content') if k in raw]
            valid_text=bool(texts) and all(isinstance(v,str) for v in texts)
            output='\n'.join(texts) if valid_text else ''
            m=re.search(r'(?m)^Ran ([1-9][0-9]*) tests? in [0-9.]+s\s*$',output)
            truncated='truncated' in raw and raw['truncated'] is not False
            failures=bool(re.search(r'(?i)\bFAILED\b|\bERROR\b|FAIL:|Traceback',output)) or bool(raw.get('failure_markers'))
            # A visible OK tail cannot prove an omitted middle contained no failure.
            ok=(valid_codes and exit_code==0 and valid_text and m is not None
                and re.search(r'(?m)^OK(?: \(skipped=\d+\))?\s*$',output) is not None
                and not truncated and not failures and not raw.get('isError') and not raw.get('error'))
            complete=pre.get('complete') and post.get('complete')
            same=pre.get('artifact_versions')==post.get('artifact_versions')
            no_conflict=not ticket['concurrent'] and t.get('evidence_revision',0)==ticket['write_revision']
            receipt=dict(schema_revision=1,receipt_id='vr-'+uuid.uuid4().hex,ticket_id=ticket['ticket_id'],kind='execution_verification',
                         task_id=row['task'],run_id=row['run'],epoch=row['epoch'],call_id=cid,criterion_id=ticket['criterion_id'],
                         criterion_definition_hash=ticket['criterion_definition_hash'],command_fingerprint=ticket['command_fingerprint'],
                         cwd=ticket['cwd'],parser_revision=ticket['parser_revision'],pre=pre,post=post,
                         started_seq=ticket['started_seq'],result_seq=rt.store.get_session(row['task'])['next_seq']-1,
                         captured_seq=rt.store.get_session(row['task'])['next_seq']-1,
                         execution_result=dict(exit_code=exit_code,recognized_summary=bool(m),passed=bool(ok),
                                               output_truncated=truncated,failure_markers_observed=failures),
                         scope_quality=dict(complete=bool(complete),same_version=bool(same),no_known_conflict=bool(no_conflict)),
                         external_writers='not_proven_quiescent',write_revision=ticket['write_revision'],
                         evidence_refs=['call:'+cid],supports_criterion=bool(complete and same and no_conflict and ok))
            receipt['receipt_hash']=digest(receipt)
            rt.db.execute('INSERT INTO verification_receipts VALUES (?,?,?,?)',(receipt['receipt_id'],row['task'],cid,wire(receipt)))
            rt.db.execute("UPDATE verification_tickets SET state='completed' WHERE id=?",(ticket['ticket_id'],))

    def list(self,tid):
        rt=self.rt
        with rt.store.lock:
            t=rt.task(tid)
            rows=rt.db.execute('SELECT data FROM verification_receipts WHERE task=? ORDER BY rowid DESC LIMIT 200',(tid,)).fetchall()
            items=[json.loads(row['data']) for row in rows]
        for receipt in items:
            paths=list(receipt['post'].get('artifact_versions',{}))
            current=self.capture(dict(paths=paths,cwd=receipt['cwd']),persist=False)
            known_write=False
            with rt.store.lock:
                for row in rt.db.execute('SELECT data FROM calls WHERE task=?',(tid,)).fetchall():
                    call=json.loads(row['data'])
                    if call.get('evidence_revision',0)<=receipt['write_revision']:continue
                    for target in call.get('tool_input',{}).values():
                        try:
                            actual=safe_path(receipt['cwd'],target)
                            if any(actual==p or p.startswith(actual+os.sep) for p in paths):known_write=True
                        except (ValueError,TypeError):pass
            if not current['complete']:validity='unknown'
            elif known_write or current['artifact_versions']!=receipt['post'].get('artifact_versions'):validity='stale'
            elif t.get('evidence_revision',0)!=receipt['write_revision']:validity='unknown'
            else:validity='valid'
            receipt['validity']=validity
        return dict(receipts=items,missing_history='not_recorded',external_writers='not_proven_quiescent')
