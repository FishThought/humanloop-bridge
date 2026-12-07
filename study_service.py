"""Private, post-acceptance POE sessions. No execution or task control authority."""
import copy,json,re,sqlite3,time,uuid
from contracts import ContractError,digest,wire
from offline_trace.dataset import Redactor
from distiller.privacy import discover,redact_export
from translator.step4 import project_step4

PURPOSES=('study_guide_generate','study_guide_followup')
NOTICE='记录中的路线不是唯一正确答案；其他预测不按是否一致判错。'


class StudyService:
    def __init__(self,rt):
        self.rt=rt
        rt.db.executescript('''CREATE TABLE IF NOT EXISTS study_sessions(id TEXT PRIMARY KEY,owner TEXT NOT NULL,body TEXT NOT NULL,hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS study_turns(id TEXT PRIMARY KEY,session TEXT NOT NULL,kind TEXT NOT NULL,body TEXT NOT NULL,hash TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS study_prediction_once ON study_turns(session) WHERE kind='prediction';
        CREATE TABLE IF NOT EXISTS study_contexts(id TEXT PRIMARY KEY,session TEXT NOT NULL,owner TEXT NOT NULL,body TEXT NOT NULL,hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS study_operations(id TEXT PRIMARY KEY,intent_hash TEXT NOT NULL,session TEXT NOT NULL,result TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS study_deleted(id TEXT PRIMARY KEY,owner TEXT NOT NULL);''')
        rt.db.executescript('CREATE TABLE IF NOT EXISTS study_deleted_operations(id TEXT PRIMARY KEY);')

    @property
    def readers(self):return self.rt.explanations.readers
    def owner(self,source):return self.rt.explanations.owner(source)
    def selection(self,j,d):return self.rt.explanations.selection(j,d)
    def checked(self,row,label):
        if not row:raise ContractError('study.'+label+'_missing',409)
        raw,expected=(row[0],row[1]) if isinstance(row,tuple) else (row['body'],row['hash'])
        body=json.loads(raw)
        if digest(body)!=expected:raise ContractError('study.'+label+'_integrity',409)
        return body

    def read(self,source,sid):
        if not isinstance(sid,str) or not re.fullmatch(r'[0-9a-f]{64}',sid):raise ContractError('study.snapshot_id')
        self.rt.explanations.source(source)
        entry,db,key=self.readers._open(source)
        try:
            snapshot=self.checked(db.execute('SELECT body,hash FROM snapshots WHERE id=?',(sid,)).fetchone(),'snapshot')
            if entry.get('scope_id') not in (None,snapshot['scope_id']):raise ContractError('study.source_scope',409)
            facts=self.checked(db.execute("SELECT body,hash FROM reader_facts WHERE snapshot_id=? AND revision='reader-facts/v1'",(sid,)).fetchone(),'facts')
            with self.rt.store.lock:bound=self.rt.frozen_verification.bound(source,entry,snapshot)
            projection=project_step4(snapshot,facts,bound)
            # Only persistent, hash-checked semantic snapshots may define a prefix. Never trim a later tree.
            rows=db.execute('SELECT body,hash FROM snapshots WHERE scope=? ORDER BY ordinal LIMIT 2049',(snapshot['scope_id'],)).fetchall()
            if len(rows)>2048:raise ContractError('study.snapshot_scan_limit',409)
            history=[self.checked(r,'history') for r in rows]
        finally:db.close()
        binding=digest(dict(entry=entry,key_sha256=__import__('hashlib').sha256(key).hexdigest(),snapshot=snapshot,facts=facts,verification=projection['verification_view']))
        return snapshot,projection,history,key,binding

    def eligible(self,projection):
        if projection['study_eligibility']['learning_mode']!='eligible_verified':raise ContractError('study.verified_closed_task_required',403)

    def choices(self,snapshot,projection,history):
        cut=snapshot['identity']['semantic_seq'];result=[]
        for p in sorted(projection['views']['pivots']['candidates'],key=lambda p:(p['kind']!='transition',p['before_cut'])):
            before=[s for s in history if s['identity']['semantic_seq']<=p['before_cut'] and any(n['id']==p['from_id'] for n in s['tree']['nodes'])]
            after=[s for s in history if p['after_cut']<=s['identity']['semantic_seq']<=cut and any(n['id']==p['node_id'] for n in s['tree']['nodes'])]
            if not before or not after:continue
            pre=max(before,key=lambda s:s['identity']['semantic_seq']);post=min(after,key=lambda s:s['identity']['semantic_seq'])
            from translator.verification_view import pivot_candidates
            actual=next((q for q in pivot_candidates(post) if q['from_id']==p['from_id'] and q['node_id']==p['node_id'] and q['evidence_refs']==p['evidence_refs']),None)
            if not actual:continue
            pid=digest(dict(scope=snapshot['scope_id'],before=pre['snapshot_id'],after=post['snapshot_id'],pivot=actual))
            if any(x['pivot_id']==pid for x in result):continue
            result.append(dict(pivot_id=pid,before=pre,after=post,pivot=actual))
            if len(result)==2:break
        return result

    def candidates(self,source,snapshot_id):
        snapshot,projection,history,key,binding=self.read(source,snapshot_id)
        e=copy.deepcopy(projection['study_eligibility']);valid=e['learning_mode']=='eligible_verified'
        choices=self.choices(snapshot,projection,history) if valid else []
        return dict(display_snapshot_id=snapshot_id,eligible=valid,reason_codes=e['reason_codes'] if not valid else [] if choices else ['no_persisted_before_after_pair'],
            candidates=[dict(pivot_id=c['pivot_id'],prefix_cut=c['before']['identity']['semantic_seq'],
                gap_to_decision=c['pivot']['before_cut']-c['before']['identity']['semantic_seq'],label='决策点 '+str(i+1)) for i,c in enumerate(choices)],
            notice=NOTICE,extra_model_calls=0,target_seconds=90,max_followups=2)

    def load(self,owner,sid):
        if not isinstance(sid,str) or not re.fullmatch(r'study-[0-9a-f]{32}',sid):raise ContractError('study.session_id')
        with self.rt.store.lock:
            if self.rt.db.execute('SELECT id FROM study_deleted WHERE id=? AND owner=?',(sid,owner)).fetchone():raise ContractError('study.session_deleted',410)
            s=self.checked(self.rt.db.execute('SELECT body,hash FROM study_sessions WHERE id=? AND owner=?',(sid,owner)).fetchone(),'session')
        return s
    def save(self,s):self.rt.db.execute('INSERT OR REPLACE INTO study_sessions VALUES (?,?,?,?)',(s['session_id'],s['owner'],wire(s),digest(s)))
    def turn(self,s,kind,body,tid=None):
        tid=tid or 'st-'+uuid.uuid4().hex;value=dict(body,created_at=time.time())
        old=self.rt.db.execute('SELECT body FROM study_turns WHERE id=?',(tid,)).fetchone()
        if old:return
        self.rt.db.execute('INSERT INTO study_turns VALUES (?,?,?,?,?)',(tid,s['session_id'],kind,wire(value),digest(value)))
    def turns(self,s):
        with self.rt.store.lock:rows=self.rt.db.execute('SELECT kind,body,hash FROM study_turns WHERE session=? ORDER BY rowid',(s['session_id'],)).fetchall()
        return [dict(kind=r['kind'],**self.checked(r,'turn')) for r in rows]
    def replay(self,source,action,body):
        rid=body.get('request_id')
        if not isinstance(rid,str) or not 1<=len(rid)<=128:raise ContractError('request_id_required')
        op=digest(dict(owner=self.owner(source),request_id=rid));intent=digest(dict(source=source,action=action,body=body))
        if self.rt.db.execute('SELECT id FROM study_deleted_operations WHERE id=?',(op,)).fetchone():raise ContractError('study.operation_deleted',410)
        row=self.rt.db.execute('SELECT * FROM study_operations WHERE id=?',(op,)).fetchone()
        if row and row['intent_hash']!=intent:raise ContractError('study.request_id_conflict',409)
        return op,intent,json.loads(row['result']) if row else None
    def remember(self,op,intent,sid,result):self.rt.db.execute('INSERT INTO study_operations VALUES (?,?,?,?)',(op,intent,sid,wire(result)))

    def frozen_frame(self,source,snapshot,node_ids,key):
        # Reuse the existing final redaction and node-owned reference export, not browser text.
        out=[];goal=None;criteria=[]
        for node_id in node_ids:
            node=next((n for n in snapshot['tree']['nodes'] if n['id']==node_id),None)
            if not node or not node.get('refs'):continue
            c=self.rt.explanations._material(source,dict(snapshot_id=snapshot['snapshot_id'],purpose='evidence_explain',node_id=node_id,
                familiarity='intermediate',goal_mode='review_study',analogy_enabled=False))
            v=c['model_input'];out.append(dict(node=v['nodes'][0],evidence_summaries=v['evidence_summaries']))
            if goal is None:
                goal=v['goal'];criteria=[{k:item.get(k) for k in ('criterion_id','text','status')} for item in v['verification_view']['criteria']]
        if not out:raise ContractError('study.no_supported_frame',409)
        return dict(snapshot_id=snapshot['snapshot_id'],through_seq=snapshot['identity']['semantic_seq'],nodes=out,raw_tape_not_mounted=True,
                    goal=goal,known_criteria=criteria[:8],omitted_criteria=max(0,len(criteria)-8))

    def create(self,source,body):
        if not isinstance(body,dict) or set(body)!={'request_id','snapshot_id','pivot_id','familiarity'} or body['familiarity'] not in ('novice','intermediate','expert') or not isinstance(body['pivot_id'],str) or not re.fullmatch(r'[0-9a-f]{64}',body['pivot_id']):raise ContractError('study.create_fields')
        with self.rt.tx():
            op,intent,prior=self.replay(source,'create',body)
        if prior:return self.state(source,prior['session_id'])
        snapshot,projection,history,key,binding=self.read(source,body['snapshot_id']);self.eligible(projection)
        c=next((x for x in self.choices(snapshot,projection,history) if x['pivot_id']==body['pivot_id']),None)
        if not c:raise ContractError('study.pivot_not_eligible_or_no_prefix_pair',409)
        material=self.material(source,c,projection,key)
        s=dict(session_id='study-'+uuid.uuid4().hex,owner=self.owner(source),source_id=source,display_snapshot_id=body['snapshot_id'],
            pivot_id=body['pivot_id'],familiarity=body['familiarity'],binding=binding,source_config_hash=digest(self.readers.sources[source]),
            frames=material,frame_hash=digest(material),state='comparing' if body['familiarity']=='expert' else 'predicting',followups_used=0,
            generate_job_id=None,created_at=time.time(),target_seconds=90)
        with self.rt.tx():
            op,intent,prior=self.replay(source,'create',body)
            if not prior:
                self.save(s)
                if s['state']=='comparing':self.turn(s,'skipped',dict(reason='expert_default_no_scaffolding'))
                self.remember(op,intent,s['session_id'],dict(session_id=s['session_id']))
        return self.state(source,prior['session_id'] if prior else s['session_id'])

    def material(self,source,c,projection,key):
        before=self.frozen_frame(source,c['before'],[c['pivot']['from_id']],key)
        after=self.frozen_frame(source,c['after'],list(dict.fromkeys([c['pivot']['from_id'],c['pivot']['node_id']])),key)
        material=dict(pivot=c['pivot'],before=before,after=after,verification_reality=projection['verification_view'])
        redactor=Redactor(key);discover(redactor,material);return redact_export(redactor,material)

    def sessions(self,source,snapshot_id=None):
        with self.rt.store.lock:rows=self.rt.db.execute('SELECT body,hash FROM study_sessions WHERE owner=? ORDER BY rowid DESC LIMIT 30',(self.owner(source),)).fetchall()
        values=[self.checked(r,'session') for r in rows]
        return dict(sessions=[{k:s[k] for k in ('session_id','display_snapshot_id','state','familiarity','created_at')} for s in values if snapshot_id is None or s['display_snapshot_id']==snapshot_id])

    def preflight(self,source,purpose):
        a=self.rt.assistant;d=a.descriptor();health=a.request(d,'GET','/v1/health')
        if purpose not in health.get('purposes',[]):raise ContractError('study.host_purpose_unavailable',503)
        return self.selection(dict(identity=dict(source_id=source)),d)

    def session_current(self,s,check_files=True):
        entry=self.rt.explanations.source(s['source_id'])
        if digest(entry)!=s['source_config_hash']:raise ContractError('study.source_changed',409)
        if check_files:
            snap,proj,hist,key,binding=self.read(s['source_id'],s['display_snapshot_id']);self.eligible(proj)
            if binding!=s['binding']:raise ContractError('study.acceptance_or_source_changed',409)
            c=next((x for x in self.choices(snap,proj,hist) if x['pivot_id']==s['pivot_id']),None)
            if not c:raise ContractError('study.prefix_pair_changed',409)
            if self.material(s['source_id'],c,proj,key)!=s['frames']:raise ContractError('study.frame_content_changed',409)
        return s

    def state(self,source,sid,check_files=True):
        s=self.load(self.owner(source),sid)
        try:self.session_current(s,check_files);current=True
        except (ValueError,OSError,KeyError,sqlite3.Error):current=False
        value=dict(session_id=sid,display_snapshot_id=s['display_snapshot_id'],familiarity=s['familiarity'],state=s['state'],stale=not current,
            before_cut=s['frames']['before']['through_seq'],before=s['frames']['before'] if current else None,
            question='只根据此时已有证据，你会先核对什么，再决定下一步？请写一句预测。',notice=NOTICE,
            followups_used=s['followups_used'],max_followups=2,target_seconds=90,elapsed_seconds=max(0,int(time.time()-s['created_at'])),
            prediction_is_practice_not_exam=True,private_local_storage=True)
        if current and s['state']!='predicting':
            value.update(after_cut=s['frames']['after']['through_seq'],after=s['frames']['after'],recorded_transition=s['frames']['pivot'],
                verification_reality=s['frames']['verification_reality'],turns=self.turns(s),
                pitfall_notice='只复盘记录中的换路依据；没有独立排除证据时，不把旧路线定为死路。')
            with self.rt.store.lock:rows=self.rt.db.execute('SELECT data FROM assistant_jobs WHERE task=? ORDER BY rowid',(s['owner'],)).fetchall()
            value['jobs']=[]
            for row in rows:
                j=json.loads(row['data'])
                if j.get('study_session_id')==sid:
                    v=self.rt.assistant.public(j)
                    if v.get('stale'):v['result']=None
                    value['jobs'].append(v)
        return value

    def change(self,source,action,body):
        fields={'predict':{'request_id','session_id','prediction'},'reveal':{'request_id','session_id'},
            'jobs':{'request_id','session_id','purpose','confirm_additional_cost','learner_turn'},'cancel':{'request_id','session_id','job_id'}}
        if not isinstance(body,dict) or action not in fields or set(body)!=fields[action]:raise ContractError('study.action_fields')
        s=self.load(self.owner(source),body['session_id']);self.session_current(s)
        with self.rt.tx():_,_,prior=self.replay(source,action,body)
        if prior:return prior
        if action=='jobs':
            if body['purpose'] not in PURPOSES or body['confirm_additional_cost'] is not True:raise ContractError('study.purpose_or_explicit_cost_required')
            if s['state']=='predicting':raise ContractError('study.prediction_or_explicit_skip_required',409)
            if body['purpose']=='study_guide_followup' and s['followups_used']>=2:raise ContractError('study.two_round_limit',409)
            if body['purpose']=='study_guide_followup' or not s['generate_job_id']:self.preflight(source,body['purpose'])
        launch=None
        with self.rt.tx():
            op,intent,prior=self.replay(source,action,body)
            if prior:return prior
            s=self.load(self.owner(source),body['session_id']);self.session_current(s,False)
            if action=='predict':
                p=body['prediction']
                if s['state']!='predicting':raise ContractError('study.prediction_is_immutable',409)
                if not isinstance(p,str) or not 1<=len(p.strip())<=2000:raise ContractError('study.prediction_limit')
                self.turn(s,'prediction',dict(text=p,recorded_before_observation=True));s['state']='observing';self.save(s)
                result=dict(session_id=s['session_id'],prediction_recorded=True)
            elif action=='reveal':
                if s['state']=='predicting':self.turn(s,'skipped',dict(reason='user_explicit_direct_comparison'))
                s['state']='comparing';self.save(s);result=dict(session_id=s['session_id'],revealed=True)
            elif action=='cancel':
                j=self.rt.assistant.job(s['owner'],body['job_id'])
                if j.get('study_session_id')!=s['session_id']:raise ContractError('study.job_session_mismatch')
                if j['state'] in ('queued','running','cancel_requested'):
                    j['state']='cancel_requested' if j['dispatched'] else 'cancelled_unknown_upstream';self.rt.assistant.save(j)
                result=dict(job=self.rt.assistant.public(j,False))
            else:
                if body['purpose'] not in PURPOSES or body['confirm_additional_cost'] is not True:raise ContractError('study.purpose_or_explicit_cost_required')
                if s['state']=='predicting':raise ContractError('study.prediction_or_explicit_skip_required',409)
                follow=body['purpose']=='study_guide_followup';turn=body['learner_turn']
                if follow and (not isinstance(turn,str) or not 1<=len(turn.strip())<=1000):raise ContractError('study.learner_turn_required')
                if not follow and turn is not None:raise ContractError('study.generate_turn_must_be_null')
                if not follow and s['generate_job_id']:
                    result=dict(job=self.rt.assistant.public(self.rt.assistant.job(s['owner'],s['generate_job_id']),False))
                else:
                    if follow and s['followups_used']>=2:raise ContractError('study.two_round_limit',409)
                    context=self.context(s,body['purpose'],turn)
                    j=self.rt.assistant.enqueue(s['owner'],context['model_input'],False,purpose=body['purpose'])
                    j['study_session_id']=s['session_id'];j['verification_reality']=s['frames']['verification_reality'];self.rt.assistant.save(j)
                    if follow:
                        s['followups_used']+=1;self.turn(s,'learner_turn',dict(text=turn,round=s['followups_used'],job_id=j['job_id']))
                    else:s['generate_job_id']=j['job_id']
                    self.save(s);launch=j['job_id'];result=dict(job=self.rt.assistant.public(j,False))
            self.remember(op,intent,s['session_id'],result)
        if launch:self.rt.assistant.start(launch)
        return result

    def context(self,s,purpose,learner_turn):
        _,_,_,key,_=self.read(s['source_id'],s['display_snapshot_id'])
        frames=s['frames'];turns=self.turns(s)
        dialogue=[]
        for t in [x for x in turns if x['kind'] in ('explanation','followup','learner_turn')][-4:]:
            raw=t['text'] if t['kind']=='learner_turn' else wire({k:v for k,v in t['result'].items() if k in ('explanation','alternatives_note','pitfall_card','socratic_question','feedback','uncertainty','evidence_refs')})
            dialogue.append(dict(kind=t['kind'],summary=raw[:1800],omitted_characters=max(0,len(raw)-1800)))
        payload=dict(schema_revision=1,study_kind='post_observation_practice',purpose=purpose,
            identity=dict(source_id=s['source_id'],display_snapshot_id=s['display_snapshot_id'],study_session_id=s['session_id']),
            before_cut=frames['before']['through_seq'],after_cut=frames['after']['through_seq'],before=frames['before'],after=frames['after'],
            recorded_transition=frames['pivot'],familiarity=s['familiarity'],prediction=next((t['text'] for t in turns if t['kind']=='prediction'),None),
            learner_turn=learner_turn,round=s['followups_used']+1 if purpose=='study_guide_followup' else 0,
            prior_dialogue=dialogue,
            verification_view=frames['verification_reality'],notice=NOTICE)
        payload['node_evidence']={}
        for frame in (frames['before'],frames['after']):
            for item in frame['nodes']:
                n=item['node'];payload['node_evidence'].setdefault(n['node_id'],[])
                payload['node_evidence'][n['node_id']]=sorted(set(payload['node_evidence'][n['node_id']]+n['evidence_refs']))
        redactor=Redactor(key);discover(redactor,payload);payload=redact_export(redactor,payload)
        cid=digest(dict(payload=payload,binding=s['binding'],frame_hash=s['frame_hash']));payload['context_id']=cid
        if len(wire(payload).encode('utf-8'))>24576:raise ContractError('study.input_over_24KiB',413)
        c=dict(context_id=cid,session_id=s['session_id'],model_input=payload,binding=s['binding'],frame_hash=s['frame_hash'])
        self.rt.db.execute('INSERT OR IGNORE INTO study_contexts VALUES (?,?,?,?,?)',(cid,s['session_id'],s['owner'],wire(c),digest(c)))
        return c

    def assert_current(self,owner,cid,check_workspace=True):
        with self.rt.store.lock:row=self.rt.db.execute('SELECT body,hash FROM study_contexts WHERE id=? AND owner=?',(cid,owner)).fetchone()
        c=self.checked(row,'context');s=self.load(owner,c['session_id']);self.session_current(s,check_workspace)
        if s['state']=='predicting' or s['binding']!=c['binding'] or s['frame_hash']!=c['frame_hash']:raise ContractError('study.context_stale',409)
        return c
    def status(self,owner,cid):
        try:self.assert_current(owner,cid);return dict(current=True,reason=None)
        except (ValueError,OSError,KeyError,sqlite3.Error):return dict(current=False,reason='study_deleted_or_source_changed')

    def validate_output(self,j,out):
        c=self.assert_current(j['task_id'],j['context_id']);v=c['model_input'];refs=set(r for rr in v['node_evidence'].values() for r in rr)
        def text(value,limit):return isinstance(value,str) and 1<=len(value.strip())<=limit
        def rr(value):return isinstance(value,list) and 1<=len(value)<=8 and all(isinstance(r,str) and r in refs for r in value) and len(set(value))==len(value)
        if j['purpose']=='study_guide_generate':
            if not isinstance(out,dict) or set(out)!={'explanation','alternatives_note','pitfall_card','evidence_refs'} or not text(out['explanation'],1200) or not text(out['alternatives_note'],600):raise ContractError('study.output.generate_fields')
            p=out['pitfall_card']
            if not isinstance(p,dict) or set(p)!={'lesson','boundary','evidence_refs'} or not text(p['lesson'],600) or not text(p['boundary'],600) or not rr(p['evidence_refs']):raise ContractError('study.output.pitfall_boundary')
        else:
            if not isinstance(out,dict) or set(out)!={'socratic_question','feedback','uncertainty','evidence_refs'} or not text(out['socratic_question'],400) or not text(out['feedback'],1000) or not text(out['uncertainty'],600):raise ContractError('study.output.followup_fields')
            if out['socratic_question'].count('?')+out['socratic_question'].count('？')>1:raise ContractError('study.output.one_question_only')
        if not rr(out['evidence_refs']):raise ContractError('study.output.invalid_refs')
        if re.search(r'你答错了|你的答案错误|唯一正确答案是|the only correct answer',wire(out),re.I):raise ContractError('study.output.not_unique_ground_truth')
        return dict(copy.deepcopy(out),authority='learning_interpretation_not_verification',notice=NOTICE,
            verification_reality=v['verification_view'],before_cut=v['before_cut'],after_cut=v['after_cut'],creates_delivery=False,changes_verification=False)

    def accepted(self,j):
        s=self.load(j['task_id'],j['study_session_id']);self.session_current(s,False)
        self.turn(s,'explanation' if j['purpose']=='study_guide_generate' else 'followup',dict(result=j['result'],job_id=j['job_id']),tid='result-'+j['job_id'])

    def delete(self,source,body):
        if not isinstance(body,dict) or set(body)!={'request_id','session_id'}:raise ContractError('study.delete_fields')
        owner=self.owner(source);sid=body['session_id']
        with self.rt.tx():
            op,intent,prior=self.replay(source,'delete',body)
            if prior:return prior
            s=self.load(owner,sid)
            rows=self.rt.db.execute('SELECT data FROM assistant_jobs WHERE task=?',(owner,)).fetchall();jobs=[json.loads(r['data']) for r in rows]
            jobs=[j for j in jobs if j.get('study_session_id')==sid]
            for j in jobs:
                if j['state'] in ('queued','running','cancel_requested'):j['state']='cancel_requested';self.rt.assistant.save(j)
            self.rt.db.execute('INSERT OR IGNORE INTO study_deleted VALUES (?,?)',(sid,owner))
            # Delete first: a late dispatcher cannot recreate a missing job/session or publish a result.
            for j in jobs:
                self.rt.db.execute('DELETE FROM assistant_usage WHERE job=?',(j['job_id'],));self.rt.db.execute('DELETE FROM assistant_jobs WHERE id=?',(j['job_id'],))
            for row in self.rt.db.execute('SELECT id FROM study_operations WHERE session=?',(sid,)).fetchall():self.rt.db.execute('INSERT OR IGNORE INTO study_deleted_operations VALUES (?)',(row['id'],))
            for table in ('study_contexts','study_turns','study_operations'):self.rt.db.execute('DELETE FROM '+table+' WHERE session=?',(sid,))
            self.rt.db.execute('DELETE FROM study_sessions WHERE id=?',(sid,))
            result=dict(deleted=True,session_id=sid,local_records_deleted=True,secure_erase=False,upstream_content_retraction=False,cancel_state='not_dispatched' if not any(j.get('dispatched') for j in jobs) else 'unconfirmed')
            self.remember(op,intent,sid,result)
        for j in jobs:
            if j.get('dispatched') and j.get('attempts'):
                try:
                    transport=digest(dict(job_id=j['job_id'],attempt=j['attempts'],input_hash=j['input_hash']))
                    self.rt.assistant.request(self.rt.assistant.descriptor(),'POST','/v1/jobs/'+transport+'/cancel',{})
                except Exception:pass
        return result
