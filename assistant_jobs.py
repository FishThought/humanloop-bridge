"""Isolated, bounded assistant jobs; no general LLM proxy or automatic control writes."""
import json
import copy
import os
from pathlib import Path
import re
import threading
import time
import uuid
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
from contracts import ContractError, digest, wire, safe_path


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ContractError('assistant.redirect_refused',503)


class AssistantJobs:
    PURPOSES=('contract_draft','guidance_preview','delivery_review','diff_review')
    READER_PURPOSES=('storyline_explain','evidence_explain','study_guide_generate','study_guide_followup')
    PROTOCOLS={
        'contract_draft':dict(context_provider='self',validator='validate_contract_output',auth_mode='task_control',prompt_revision='contract-draft/v1'),
        'guidance_preview':dict(context_provider='decisions',validator='validate_output',auth_mode='task_control',prompt_revision='guidance-preview/v1'),
        'diff_review':dict(context_provider='reviews',validator='validate_output',auth_mode='task_control',prompt_revision='diff-review/v1'),
        'delivery_review':dict(context_provider='reviews',validator='validate_output',auth_mode='task_control',prompt_revision='delivery-review/v1'),
        'storyline_explain':dict(context_provider='explanations',validator='validate_output',auth_mode='trusted_reader_readonly',prompt_revision='storyline-explain/v1'),
        'evidence_explain':dict(context_provider='explanations',validator='validate_output',auth_mode='trusted_reader_readonly',prompt_revision='evidence-explain/v1'),
        'study_guide_generate':dict(context_provider='study',validator='validate_output',auth_mode='trusted_reader_readonly',prompt_revision='study-guide-generate/v1'),
        'study_guide_followup':dict(context_provider='study',validator='validate_output',auth_mode='trusted_reader_readonly',prompt_revision='study-guide-followup/v1'),
    }

    def service(self,purpose):
        name=self.PROTOCOLS[purpose]['context_provider']
        return self if name=='self' else getattr(self.rt,name)

    def __init__(self,runtime):
        self.rt=runtime;self.workers={};self.guard=threading.Lock()
        self.descriptor_path=runtime.store.data_dir/'assistant-jobs'/'bridge.json'
        runtime.db.executescript('''
        CREATE TABLE IF NOT EXISTS assistant_settings(task TEXT PRIMARY KEY,data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS assistant_jobs(id TEXT PRIMARY KEY,task TEXT,state TEXT,data TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS assistant_task_singleflight ON assistant_jobs(task) WHERE state IN ('queued','running','cancel_requested');
        CREATE TABLE IF NOT EXISTS assistant_usage(job TEXT,attempt INTEGER,data TEXT NOT NULL,PRIMARY KEY(job,attempt));
        ''')

    def settings(self,tid):
        row=self.rt.db.execute('SELECT data FROM assistant_settings WHERE task=?',(tid,)).fetchone()
        return json.loads(row['data']) if row else dict(enabled=False,auto_attempts=0,rounds=0,auto_plans=[])

    def context(self,tid):
        rt=self.rt;t=rt.task(tid);h=rt.data('hosts',t['host_key']);w=rt.store.planning.get(tid)
        c=rt.contracts.current(tid)
        rows=rt.db.execute('SELECT id,data FROM calls WHERE task=? ORDER BY rowid DESC LIMIT 24',(tid,)).fetchall()
        refs=['call:'+x['id'] for x in rows]
        # Only observed filenames, not arbitrary content. No private runtime paths or command bodies.
        known=[]
        for x in rows:
            args=json.loads(x['data']).get('tool_input',{})
            for v in args.values():
                try:known.append(os.path.relpath(safe_path(h['workspace_dir'],v),h['workspace_dir']).replace('\\','/'))
                except (ValueError,TypeError):pass
        identity=dict(task_id=tid,run_id=h.get('active_run_id'),epoch=h['activation_epoch'],
                      plan_revision=w['revision'],contract_version=c['version'])
        answers=[]
        for row in rt.db.execute('SELECT data FROM contract_questions WHERE task=? ORDER BY rowid',(tid,)).fetchall():
            q=json.loads(row['data'])
            if q.get('answer_id') is not None:
                answers.append(dict(question=q['question'],answer=next((x['label'] for x in q['options'] if x['id']==q['answer_id']),q['answer_id'])))
        context=dict(identity=identity,objective=t['objective'],plan=w['steps'],contract=c,
                     known_paths=sorted(set(known)),evidence_refs=refs,clarifications=answers,source_completeness='bounded_observed_paths_not_full_workspace')
        context['context_id']=digest(context)
        return context

    def redact(self,context):
        from offline_trace.dataset import Redactor
        from distiller.privacy import discover,redact_export
        from translator.reader_key import load_reader_key
        # Persistent private HMAC identity, never included in descriptors or exports.
        directory=self.rt.store.data_dir/'assistant-jobs'
        directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        safe_path(self.rt.store.data_dir,'assistant-jobs/reader-facts.key')
        key=load_reader_key(directory/'jobs.sqlite3',create=True)
        redactor=Redactor(key);discover(redactor,context)
        return redact_export(redactor,context)

    def public(self,j,check_validity=True):
        from translator.usage_ledger import normalize
        result={k:v for k,v in j.items() if k not in ('input','transport_id','selection','descriptor_instance')}
        attempts=[]
        with self.rt.store.lock:
            rows=self.rt.db.execute('SELECT attempt,data FROM assistant_usage WHERE job=? ORDER BY attempt',(j['job_id'],)).fetchall()
        for row in rows:
            value=json.loads(row['data']);receipt=value.get('receipt') or {}
            attempts.append(dict(attempt=row['attempt'],purpose=j['purpose'],usage=normalize(receipt.get('usage_chunks',[])),
                                 missing_usage=value['missing'],receipt=receipt or None))
        result['usage_attempts']=attempts
        if j['purpose']!='contract_draft':
            service=self.service(j['purpose'])
            result['validity']=service.status(j['task_id'],j['context_id']) if check_validity else dict(current=None,reason='refresh_required')
            result['stale']=j.get('stale',False) or result['validity']['current'] is False
        return result

    def state(self,tid):
        with self.rt.store.lock:
            self.rt.task(tid)
            jobs=[json.loads(x['data']) for x in self.rt.db.execute('SELECT data FROM assistant_jobs WHERE task=? ORDER BY rowid DESC LIMIT 12',(tid,)).fetchall()]
            questions=[json.loads(x['data']) for x in self.rt.db.execute('SELECT data FROM contract_questions WHERE task=? ORDER BY rowid DESC LIMIT 2',(tid,)).fetchall()]
            state=dict(settings=self.settings(tid),context=self.context(tid),questions=questions,
                       enabled_purposes=list(self.PURPOSES),provider_resource_isolation=False)
        state['jobs']=[self.public(j) for j in jobs]
        return state

    def change(self,tid,action,body):
        fields={'request_id','run_id','epoch','binding_revision','recorded_only','enabled','consent_model_calls','purpose','context_id','job_id','question_id','answer_id','confirm_additional_cost'}
        if not isinstance(body,dict) or set(body)-fields:raise ContractError('assistant.unknown_fields')
        request=body.get('request_id')
        if not isinstance(request,str) or not request:raise ContractError('request_id_required')
        rt=self.rt;launch=None
        if action=='jobs' and body.get('purpose') in ('guidance_preview','diff_review','delivery_review'):
            # File reads never hold the global admission/SQLite transaction lock.
            with rt.tx():
                intent=dict(task=tid,action=action,body=body)
                prior=rt.replay('assistant:'+request,intent)
                if prior:
                    _,_,run=rt.controls.active(tid)
                    if body.get('run_id')!=run['run_id'] or body.get('epoch')!=run['epoch']:raise ContractError('assistant.stale_replayed_run',409)
                    return prior
                rt.controls.fence(tid,body)
            service=self.service(body['purpose'])
            checked=service.assert_current(tid,body.get('context_id'))
            if body['purpose']!='guidance_preview' and checked['purpose']!=body['purpose']:raise ContractError('review.context_purpose_mismatch',409)
        with rt.tx():
            intent=dict(task=tid,action=action,body=body)
            prior=rt.replay('assistant:'+request,intent)
            if prior:
                _,_,run=rt.controls.active(tid)
                if body.get('run_id')!=run['run_id'] or body.get('epoch')!=run['epoch']:raise ContractError('assistant.stale_replayed_run',409)
                return prior
            t,h,r=rt.controls.fence(tid,body)
            settings=self.settings(tid)
            if action=='settings':
                if type(body.get('enabled')) is not bool:raise ContractError('assistant.enabled_boolean_required')
                if body['enabled'] and body.get('consent_model_calls') is not True:raise ContractError('assistant.model_consent_required')
                settings['enabled']=body['enabled'];self.save_settings(tid,settings)
                result=dict(settings=settings)
            elif action=='jobs':
                if body.get('confirm_additional_cost') is not True:raise ContractError('assistant.cost_confirmation_required')
                purpose=body.get('purpose')
                if purpose not in self.PURPOSES:raise ContractError('assistant.purpose_unknown')
                if purpose=='contract_draft':
                    if not settings['enabled']:raise ContractError('assistant.disabled',409)
                    context=self.context(tid)
                    if body.get('context_id')!=context['context_id']:raise ContractError('assistant.context_stale',409)
                    if not context['identity']['plan_revision']:raise ContractError('assistant.plan_required',409)
                elif purpose=='guidance_preview':
                    value=rt.decisions.assert_current(tid,body.get('context_id'),check_workspace=False)
                    context=value['model_input']
                else:
                    value=rt.reviews.assert_current(tid,body.get('context_id'),check_workspace=False)
                    if value['purpose']!=purpose:raise ContractError('review.context_purpose_mismatch',409)
                    context=value['model_input']
                job=self.enqueue(tid,context,automatic=False,purpose=purpose)
                launch=job['job_id'];result=dict(job=self.public(job,check_validity=False))
            elif action=='cancel':
                j=self.job(tid,body.get('job_id'))
                if j['state'] in ('queued','running','cancel_requested'):
                    j['state']='cancel_requested' if j.get('dispatched') else 'cancelled_unknown_upstream'
                    self.save(j)
                result=dict(job=self.public(j,check_validity=False))
            elif action=='answers':
                row=rt.db.execute('SELECT data FROM contract_questions WHERE id=? AND task=?',(body.get('question_id'),tid)).fetchone()
                if not row:raise ContractError('assistant.question_unknown')
                q=json.loads(row['data']);value=body.get('answer_id')
                if value not in [x['id'] for x in q['options']]+['skip','unknown']:raise ContractError('assistant.answer_invalid')
                if q.get('answer_id') is not None:raise ContractError('assistant.question_already_answered',409)
                if q['context_id']!=self.context(tid)['context_id']:raise ContractError('assistant.question_stale',409)
                q['answer_id']=value
                rt.db.execute('UPDATE contract_questions SET data=? WHERE id=?',(wire(q),q['question_id']))
                result=dict(question=q,activates_contract=False)
            else:raise ContractError('assistant.action_invalid')
            rt.remember('assistant:'+request,intent,result)
        if launch:self.start(launch)
        return result

    def save_settings(self,tid,s):
        self.rt.db.execute('INSERT OR REPLACE INTO assistant_settings VALUES (?,?)',(tid,wire(s)))

    def enqueue(self,tid,context,automatic,purpose='contract_draft'):
        rt=self.rt
        if rt.db.execute("SELECT id FROM assistant_jobs WHERE task=? AND state IN ('queued','running','cancel_requested')",(tid,)).fetchone():
            raise ContractError('assistant.task_singleflight',409)
        count=rt.db.execute("SELECT COUNT(*) n FROM assistant_jobs WHERE state IN ('queued','running','cancel_requested')").fetchone()['n']
        if count>=5:raise ContractError('assistant.queue_full',429)
        # Preview contexts were already finally redacted and version-bound at capture.
        payload=copy.deepcopy(context) if purpose!='contract_draft' else self.redact(context)
        if len(wire(payload).encode())>32768:raise ContractError('assistant.input_limit')
        j=dict(schema_revision=1,job_id='aj-'+uuid.uuid4().hex,task_id=tid,purpose=purpose,state='queued',
               identity=context['identity'],context_id=context['context_id'],input_hash=digest(payload),input=payload,
               automatic=automatic,created_at=time.time(),dispatched=False,prompt_revision=self.PROTOCOLS[purpose]['prompt_revision'],auth_mode=self.PROTOCOLS[purpose]['auth_mode'],
               usage=None,missing_usage=True,attempts=0,retry_count=0)
        if purpose in self.READER_PURPOSES:j['verification_reality']=copy.deepcopy(payload['verification_view'])
        rt.db.execute('INSERT INTO assistant_jobs VALUES (?,?,?,?)',(j['job_id'],tid,'queued',wire(j)))
        return j

    def schedule(self,tid):
        # Called by plan commit; the worker acquires the same lock after the outer transaction.
        settings=self.settings(tid)
        if not settings['enabled']:return
        context=self.context(tid);revision=context['identity']['plan_revision']
        if revision in settings['auto_plans'] or settings['auto_attempts']>=3:return
        try:
            j=self.enqueue(tid,context,True)
        except ContractError:
            return
        settings['auto_plans'].append(revision);self.save_settings(tid,settings)
        self.start(j['job_id'])

    def job(self,tid,jid):
        with self.rt.store.lock:
            return self._job(tid,jid)

    def _job(self,tid,jid):
        row=self.rt.db.execute('SELECT data FROM assistant_jobs WHERE id=? AND task=?',(jid,tid)).fetchone()
        if not row:raise ContractError('assistant.job_unknown',404)
        j=json.loads(row['data'])
        # A crashed dispatcher has an unknown upstream outcome; never silently rerun it.
        if j['state'] in ('running','cancel_requested','queued') and time.time()-j['created_at']>75 and jid not in self.workers:
            j.update(state='unconfirmed',error='dispatcher_receipt_missing',missing_usage=True)
            self.save(j)
        return j

    def save(self,j):
        self.rt.db.execute('UPDATE assistant_jobs SET state=?,data=? WHERE id=?',(j['state'],wire(j),j['job_id']))

    def descriptor(self):
        p=self.descriptor_path
        # The path is server-owned. No browser-supplied descriptor/path/URL is accepted.
        for part in [p]+list(p.parents):
            if part.is_symlink() or part.exists() and getattr(os.lstat(str(part)),'st_file_attributes',0)&0x400:
                raise ContractError('assistant.descriptor_links_forbidden',503)
        try:
            if p.stat().st_size>8192:raise ValueError()
            d=json.loads(p.read_text(encoding='utf-8'))
        except (OSError,ValueError):raise ContractError('assistant.host_unavailable',503)
        if not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}',d.get('url','')) or not re.fullmatch(r'[a-f0-9]{64}',d.get('token','')):
            raise ContractError('assistant.invalid_descriptor',503)
        return d

    def request(self,d,method,path,body=None):
        data=wire(body).encode() if body is not None else None
        req=Request(d['url']+path,data=data,method=method,headers={'Authorization':'Bearer '+d['token'],'Content-Type':'application/json'})
        opener=build_opener(ProxyHandler({}),NoRedirect())
        with opener.open(req,timeout=5) as r:
            data=r.read(65537)
            if len(data)>65536:raise ContractError('assistant.host_response_limit',503)
            return json.loads(data.decode('utf-8'))

    def start(self,jid):
        with self.guard:
            if jid in self.workers:return
            t=threading.Thread(target=self.run,args=(jid,),daemon=True,name='hlb-assistant-job')
            self.workers[jid]=t;t.start()

    def run(self,jid):
        rt=self.rt
        try:
            # This queue is independent of intent translation. Only one assistant dispatch at a time.
            with getattr(self,'dispatch_lock',self._dispatch_lock()):
                with rt.tx():
                    row=rt.row('assistant_jobs',jid)
                    if not row:return
                    j=json.loads(row['data'])
                    if j['state']!='queued':return
                    if j['purpose']=='contract_draft' and not self.settings(j['task_id'])['enabled']:
                        j['state']='cancelled_unknown_upstream';self.save(j);return
                    j['state']='running';self.save(j)
                d=self.descriptor()
                if self.PROTOCOLS[j['purpose']]['auth_mode']=='trusted_reader_readonly':
                    selection=self.service(j['purpose']).selection(j,d)
                else:
                    host=rt.data('hosts',rt.task(j['task_id'])['host_key'])
                    selection=self.request(d,'GET','/v1/host-selection?host_session_id='+__import__('urllib.parse',fromlist=['quote']).quote(host['external_session_id']))
                j['model_route']={k:selection[k] for k in ('provider','model','reasoningEffort') if k in selection}
                j['prompt_sha']=(d.get('templates') or {}).get(j['prompt_revision'],{}).get('sha256') or d.get('prompt_sha')
                if j['purpose']!='contract_draft' and j['prompt_revision'] not in d.get('templates',{}):raise ContractError('assistant.host_purpose_capability_missing',503)
                if j['purpose']!='contract_draft' and self.current(j) and self.reuse_cached(j):return
                for attempt in (1,2):
                    fresh=self.current(j)
                    with rt.tx():
                        current=self.job(j['task_id'],jid)
                        if current['state'] not in ('queued','running'):
                            j=current;break
                        if not fresh or not self.current(j,check_workspace=False):
                            j.update(state='failed',stale=True,error='assistant.context_stale_before_dispatch')
                            break
                        settings=self.settings(j['task_id'])
                        if j['automatic'] and settings['auto_attempts']>=3:raise ContractError('assistant.auto_budget_exhausted',429)
                        if j['automatic']:settings['auto_attempts']+=1;self.save_settings(j['task_id'],settings)
                        j.update(dispatched=True,attempts=attempt,retry_count=attempt-1)
                        rt.db.execute('INSERT OR IGNORE INTO assistant_usage VALUES (?,?,?)',(jid,attempt,wire(dict(receipt=None,missing=True))))
                        self.save(j)
                    transport_id=digest(dict(job_id=jid,attempt=attempt,input_hash=j['input_hash']))
                    body=dict(job_id=transport_id,purpose=j['purpose'],prompt_revision=j['prompt_revision'],context=j['input'],
                              pinned_selection=selection,max_tokens=1536,timeout_ms=25000)
                    if attempt==2:body['repair_context']=j['repair_error']
                    cancel=False
                    result=self.request(d,'POST','/v1/jobs',body)
                    deadline=time.monotonic()+30
                    while result['state'] in ('queued','running'):
                        with rt.store.lock:cancel=self.job(j['task_id'],jid)['state'] in ('cancel_requested','cancelled_unknown_upstream')
                        if cancel:
                            result=self.request(d,'POST','/v1/jobs/'+transport_id+'/cancel',{});break
                        if time.monotonic()>deadline:raise ContractError('assistant.timeout_unknown_upstream',503)
                        time.sleep(.12);result=self.request(d,'GET','/v1/jobs/'+transport_id)
                    receipt=(result.get('result') or {}).get('receipt') or result.get('receipt')
                    with rt.tx():
                        rt.db.execute('UPDATE assistant_usage SET data=? WHERE job=? AND attempt=?',(wire(dict(receipt=receipt,missing=not bool(receipt and receipt.get('usage_chunks')))),jid,attempt))
                    j['usage']=receipt;j['missing_usage']=not bool(receipt and receipt.get('usage_chunks'))
                    with rt.tx():
                        if self.job(j['task_id'],jid)['state'] in ('cancel_requested','cancelled_unknown_upstream'):j['state']='cancel_requested'
                        self.save(j)
                    if result['state']!='succeeded':
                        j.update(state='cancelled_unknown_upstream' if cancel else 'failed',error=result.get('error','native_job_failed'));break
                    try:
                        output=json.loads(result['result']['text'])
                        normalized=self.validate_output(j,output)
                    except (ValueError,KeyError,TypeError) as exc:
                        j['repair_error']=str(exc)[:1000] if isinstance(exc,ContractError) else 'assistant.output.invalid_json_or_type'
                        if attempt==1:continue
                        raise ContractError('assistant.output_invalid')
                    fresh=self.current(j)
                    with rt.tx():
                        if self.job(j['task_id'],jid)['state'] in ('cancel_requested','cancelled_unknown_upstream'):
                            j['state']='cancelled_unknown_upstream'
                        elif not fresh or not self.current(j,check_workspace=False):
                            j.update(state='succeeded',result=normalized,stale=True)
                        else:
                            j.update(state='succeeded',result=normalized,stale=False)
                            service=self.service(j['purpose'])
                            if hasattr(service,'accepted'):service.accepted(j)
                            if j['purpose']=='contract_draft':self.publish_question(j)
                    break
                with rt.tx():
                    if self.job(j['task_id'],jid)['state'] in ('cancel_requested','cancelled_unknown_upstream'):j['state']='cancelled_unknown_upstream'
                    self.save(j)
        except Exception as e:
            with rt.tx():
                row=rt.row('assistant_jobs',jid)
                if row:
                    j=json.loads(row['data'])
                    known_invalid=isinstance(e,ContractError) and str(e)=='assistant.output_invalid'
                    cancelled=j['state'] in ('cancel_requested','cancelled_unknown_upstream')
                    j.update(state='cancelled_unknown_upstream' if cancelled else 'failed' if known_invalid or not j.get('dispatched') else 'unconfirmed',error=str(e) if isinstance(e,ContractError) else 'assistant.transport_or_validation_failure')
                    self.save(j)
        finally:
            with self.guard:self.workers.pop(jid,None)

    def _dispatch_lock(self):
        with self.guard:
            if not hasattr(self,'dispatch_lock'):self.dispatch_lock=threading.Lock()
            return self.dispatch_lock

    def current(self,j,check_workspace=True):
        if j['purpose']=='contract_draft':
            with self.rt.store.lock:return self.context(j['task_id'])['context_id']==j['context_id']
        service=self.service(j['purpose'])
        try:service.assert_current(j['task_id'],j['context_id'],check_workspace=check_workspace);return True
        except (ValueError,KeyError,OSError):return False

    def reuse_cached(self,j):
        rt=self.rt
        with rt.tx():
            current=self.job(j['task_id'],j['job_id'])
            if current['state'] not in ('queued','running'):return False
            rows=rt.db.execute("SELECT data FROM assistant_jobs WHERE task=? AND state='succeeded' ORDER BY rowid DESC LIMIT 100",(j['task_id'],)).fetchall()
            for row in rows:
                old=json.loads(row['data'])
                if old.get('stale') or old['purpose']!=j['purpose'] or not old.get('result'):continue
                if any(old.get(k)!=j.get(k) for k in ('input_hash','prompt_revision','prompt_sha','model_route')):continue
                if not self.current(j,check_workspace=False):return False
                j.update(state='succeeded',result=copy.deepcopy(old['result']),cache_hit=True,cache_source_job_id=old['job_id'],
                         stale=False,attempts=0,retry_count=0,dispatched=False,usage=None,missing_usage=False,billing_status='not_dispatched_cache_hit')
                service=self.service(j['purpose'])
                if hasattr(service,'accepted'):service.accepted(j)
                self.save(j);return True
        return False

    def validate_output(self,j,output):
        protocol=self.PROTOCOLS[j['purpose']]
        return getattr(self.service(j['purpose']),protocol['validator'])(j,output)

    def validate_contract_output(self,j,output):
        if not isinstance(output,dict) or set(output)!={'context_id','suggestions','clarification'} or output['context_id']!=j['context_id']:
            raise ContractError('assistant.output.context_or_fields')
        suggestions=output['suggestions']
        if not isinstance(suggestions,list) or len(suggestions)>8:raise ContractError('assistant.output.suggestions_limit')
        known=j['input']['known_paths'];refs=j['input']['evidence_refs']
        for s in suggestions:
            if not isinstance(s,dict) or set(s)!={'kind','text','scope','check','reason','example','evidence_refs','uncertainty'}:
                raise ContractError('assistant.output.suggestion_fields')
            if any(not isinstance(s[k],str) or not s[k].strip() or len(s[k])>2000 for k in ('text','reason','example')):
                raise ContractError('assistant.output.reason_example_required')
            if not isinstance(s['scope'],list) or any(x not in known for x in s['scope']):raise ContractError('assistant.output.unobserved_path')
            if not isinstance(s['evidence_refs'],list) or any(x not in refs for x in s['evidence_refs']):raise ContractError('assistant.output.invalid_refs')
        # Reuse formal contract type/capability checks, without confirming the draft.
        normalized=self.rt.contracts.normalize(j['task_id'],[dict(s,origin='assistant_suggestion') for s in suggestions])
        q=output['clarification']
        if q is not None:
            if not isinstance(q,dict) or set(q)!={'question','options'} or not isinstance(q['question'],str) or not 1<=len(q['question'])<=1000:
                raise ContractError('assistant.output.clarification_invalid')
            if not isinstance(q['options'],list) or not 2<=len(q['options'])<=3 or any(not isinstance(x,dict) or set(x)!={'id','label'} or not re.fullmatch(r'[a-z0-9_-]{1,32}',x['id']) or not isinstance(x['label'],str) or not 1<=len(x['label'])<=300 for x in q['options']):
                raise ContractError('assistant.output.options_invalid')
            if len({x['id'] for x in q['options']})!=len(q['options']) or any(x['id'] in ('skip','unknown') for x in q['options']):raise ContractError('assistant.output.options_invalid')
        return dict(context_id=j['context_id'],suggestions=normalized,clarification=q,activates_contract=False)

    def publish_question(self,j):
        q=j['result']['clarification'];settings=self.settings(j['task_id'])
        if q is None or settings['rounds']>=2:return
        q=dict(q,question_id='cq-'+uuid.uuid4().hex,context_id=j['context_id'],answer_id=None)
        self.rt.db.execute('INSERT INTO contract_questions VALUES (?,?,?)',(q['question_id'],j['task_id'],wire(q)))
        settings['rounds']+=1;self.save_settings(j['task_id'],settings)
