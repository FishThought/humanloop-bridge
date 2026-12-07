"""Transactional task ownership; legacy JSON cards remain immutable evidence files."""
from contextlib import contextmanager
import copy
import hashlib
import json
import sqlite3
import time
import uuid


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


class _Result:
    def __init__(self, cursor):
        self.rows=cursor.fetchall() if cursor.description else []
        self.lastrowid=cursor.lastrowid
    def fetchall(self): return self.rows
    def fetchone(self): return self.rows[0] if self.rows else None


class _Database:
    def __init__(self, path):
        self.path=str(path); self.connection=None
    def open(self):
        c=sqlite3.connect(self.path,check_same_thread=False,isolation_level=None)
        c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=5000'); return c
    @property
    def in_transaction(self): return bool(self.connection and self.connection.in_transaction)
    def execute(self, sql, parameters=()):
        c=self.connection or self.open()
        try: return _Result(c.execute(sql,parameters))
        finally:
            if c is not self.connection: c.close()
    def executescript(self, sql):
        c=self.open()
        try:c.executescript(sql)
        finally:c.close()


class TaskRuntime:
    def __init__(self, store):
        self.store = store
        self.db = _Database(store.data_dir / 'tasks.sqlite3')
        self._live_runtimes = set()
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS hosts(id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, host TEXT NOT NULL, data TEXT NOT NULL,
          workflow TEXT, breakpoint TEXT);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, task TEXT NOT NULL, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY, host TEXT NOT NULL, task TEXT, run TEXT,
          epoch INTEGER NOT NULL, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY, intent TEXT NOT NULL, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS host_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, host TEXT NOT NULL,
          data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS deliveries(id TEXT PRIMARY KEY, host TEXT NOT NULL, task TEXT NOT NULL, data TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS delivery_host ON deliveries(host);
        CREATE INDEX IF NOT EXISTS task_host ON tasks(host);
        CREATE INDEX IF NOT EXISTS call_run ON calls(run);
        CREATE INDEX IF NOT EXISTS event_host ON host_events(host,seq);
        ''')
        columns={r['name'] for r in self.db.execute('PRAGMA table_info(deliveries)').fetchall()}
        if 'request_id' not in columns:self.db.execute('ALTER TABLE deliveries ADD COLUMN request_id TEXT')
        self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS delivery_request ON deliveries(request_id) WHERE request_id IS NOT NULL')
        from control_runtime import TaskControls
        self.controls=TaskControls(self)
        from contracts import Contracts
        from verification_receipts import VerificationReceipts
        from assistant_jobs import AssistantJobs
        from decision_context import DecisionContexts
        from code_review import CodeReviews
        self.contracts=Contracts(self)
        self.verification=VerificationReceipts(self)
        self.decisions=DecisionContexts(self)
        self.reviews=CodeReviews(self)
        self.assistant=AssistantJobs(self)
        from verification_freeze import FrozenVerification
        self.frozen_verification=FrozenVerification(self)
        from explanation_service import ExplanationService
        self.explanations=ExplanationService(self)
        from study_service import StudyService
        self.study=StudyService(self)

    @contextmanager
    def tx(self):
        with self.store.lock:
            nested = self.db.in_transaction
            if not nested:
                self.db.connection = self.db.open()
                self.db.execute('BEGIN IMMEDIATE')
            try:
                yield
            except Exception:
                if not nested:
                    self.db.execute('ROLLBACK')
                raise
            else:
                if not nested:
                    self.db.execute('COMMIT')
            finally:
                if not nested and self.db.connection:
                    self.db.connection.close(); self.db.connection=None

    def row(self, table, key):
        with self.store.lock:
            r = self.db.execute('SELECT * FROM '+table+' WHERE id=?', (key,)).fetchone()
            return dict(r) if r else None

    def data(self, table, key):
        r = self.row(table, key)
        if not r:
            raise KeyError(table+' not found: '+str(key))
        return json.loads(r['data'])

    def put(self, table, key, data):
        self.db.execute('UPDATE '+table+' SET data=? WHERE id=?', (encode(data), key))

    def register(self, external_session_id, namespace='desktop', workspace_dir=None, title=None):
        if not isinstance(external_session_id, str) or not external_session_id or len(external_session_id)>256:
            raise ValueError('external_session_id required')
        if not isinstance(namespace, str) or not namespace or len(namespace)>256:
            raise ValueError('namespace required')
        key = 'host-'+hashlib.sha256((namespace+'\0'+external_session_id).encode()).hexdigest()[:24]
        with self.tx():
            if self.row('hosts', key):
                h = self.data('hosts', key)
                if workspace_dir: h['workspace_dir'] = workspace_dir
                if title: h['title'] = title
                self.put('hosts', key, h)
                return h
            h = dict(host_key=key, external_session_id=external_session_id, namespace=namespace,
                     workspace_dir=workspace_dir, title=title or external_session_id,
                     active_task_id=None, active_run_id=None, pending_task_id=None,
                     activation_epoch=0, binding_revision=0, applied_revision=-1,
                     connected_at=None, busy=None)
            self.db.execute('INSERT INTO hosts VALUES (?,?)', (key, encode(h)))
            self.notify(h)
            return h

    def notify(self, host):
        self.db.execute('INSERT INTO host_events(host,data) VALUES (?,?)', (host['host_key'], encode(dict(revision=host['binding_revision']))))

    def events(self, host, after=0):
        with self.store.lock:
            self.data('hosts', host)
            rows = self.db.execute('SELECT seq,data FROM host_events WHERE host=? AND seq>? ORDER BY seq LIMIT 100', (host, after)).fetchall()
            return [dict(seq=r['seq'], **json.loads(r['data'])) for r in rows]

    def task(self, tid):
        return self.data('tasks', tid)

    def project(self, meta):
        r = self.row('tasks', meta['session_id'])
        if not r: return meta
        t = json.loads(r['data'])
        t['delivery'] = self.latest_delivery(t['task_id'])
        meta.update(task_id=t['task_id'], host_key=t['host_key'], lifecycle=t['lifecycle'],
                    task=t, external_session_id=self.data('hosts', t['host_key'])['external_session_id'])
        meta['workflow'] = json.loads(r['workflow']) if r['workflow'] else None
        if r['breakpoint']: meta['breakpoint'] = json.loads(r['breakpoint'])
        return meta

    def save_projection(self, meta):
        if not self.row('tasks', meta['session_id']): return False
        self.db.execute('UPDATE tasks SET workflow=?,breakpoint=? WHERE id=?',
                        (encode(meta.get('workflow')), encode(meta['breakpoint']), meta['session_id']))
        task=self.task(meta['session_id']);self.notify(self.data('hosts',task['host_key']))
        return True

    def list_tasks(self, host=None, limit=50, offset=0, brief=False):
        limit = max(1, min(int(limit), 100)); offset = max(0, int(offset))
        with self.store.lock:
            rows = self.db.execute('SELECT id FROM tasks '+('WHERE host=? ' if host else '')+'ORDER BY rowid DESC LIMIT ? OFFSET ?',
                                   ((host,) if host else ())+(limit, offset)).fetchall()
            items=[self.store.get_session(r['id']) for r in rows]
            if brief:
                for item in items:
                    w=item.get('workflow')
                    if w:item['workflow']={k:w.get(k) for k in ('phase','revision','window','max_steps','active_step_ids')}
            return items

    def binding(self, key):
        with self.store.lock:
            h = self.data('hosts', key)
            tid = h['active_task_id'] or h['pending_task_id']
            t = self.task(tid) if tid else None
            run = self.data('runs', h['active_run_id']) if h['active_run_id'] else None
            context = self.store.planning.context(tid) if tid else None
            if context:
                context.update(session_id=tid, task_id=tid, objective=t['objective'], run_id=h['active_run_id'], epoch=h['activation_epoch'])
            return dict(host=h, task=t, run=run, workflow=context,
                        mode='closing' if run and run['state']=='closing' else 'active' if h['active_task_id'] else 'pending' if h['pending_task_id'] else 'inactive')

    def replay(self, request_id, intent):
        if not isinstance(request_id, str) or not 1<=len(request_id)<=160:
            raise ValueError('request_id required')
        row = self.row('operations', request_id)
        if row:
            if json.loads(row['intent']) != intent: raise ValueError('request_id reused with different intent')
            return json.loads(row['data'])
        return None

    def remember(self, request_id, intent, result):
        self.db.execute('INSERT INTO operations VALUES (?,?,?)', (request_id, encode(intent), encode(result)))

    def create(self, host_key, title, objective, request_id, expected_binding_revision, max_steps=5, activate=True, launch=False):
        intent = dict(action='create', host=host_key, title=title, objective=objective, revision=expected_binding_revision, max_steps=max_steps, activate=activate, launch=launch)
        if not isinstance(title, str) or not title.strip() or len(title)>200 or not isinstance(objective, str) or not objective.strip() or len(objective)>16000:
            raise ValueError('title and objective required (200/16000 characters max)')
        if type(activate) is not bool or type(launch) is not bool or (launch and not activate): raise ValueError('invalid activate/launch')
        if type(max_steps) is not int or not 1<=max_steps<=20: raise ValueError('max_steps must be 1..20')
        with self.tx():
            replay = self.replay(request_id, intent)
            if replay: return replay
            h = self.data('hosts', host_key)
            if h['binding_revision'] != expected_binding_revision: raise ValueError('stale binding revision')
            if activate and (h['active_task_id'] or h['pending_task_id']): raise ValueError('host already has an active or pending task')
            # Task ID intentionally remains a legacy-compatible hl ID for card URLs.
            meta = self.store.create_session(workspace_dir=h['workspace_dir'], title=title, agent_kind='dsh')
            tid = meta['session_id']
            t = dict(task_id=tid, host_key=host_key, title=title, objective=objective, lifecycle='open' if activate else 'draft',
                     created_at=meta['created_at'], contextual_input_refs=[], run_ids=[], close_reason=None)
            self.db.execute('INSERT INTO tasks VALUES (?,?,?,?,?)', (tid, host_key, encode(t), None, encode(meta['breakpoint'])))
            self.store.planning.configure(tid, max_steps=max_steps)
            queued = None
            if activate:
                self.arm(h, t)
                if launch: queued = self.queue_delivery(h,t,objective)
            result = dict(task_id=tid, session_id=tid, operation='pending_activation' if activate else 'draft', binding=self.binding(host_key), delivery=queued)
            self.remember(request_id, intent, result)
            return result

    def arm(self, h, t):
        from store import utc_now
        rid = 'run-'+uuid.uuid4().hex[:20]
        h['activation_epoch'] += 1; h['binding_revision'] += 1
        h.update(pending_task_id=t['task_id'], active_run_id=rid)
        r = dict(run_id=rid, task_id=t['task_id'], host_key=h['host_key'], epoch=h['activation_epoch'], state='pending',
                 created_at=utc_now(), trace_segments=[], start_anchor=None, end_anchor=None)
        t['run_ids'].append(rid)
        self.db.execute('INSERT INTO runs VALUES (?,?,?)', (rid, t['task_id'], encode(r)))
        self.put('tasks', t['task_id'], t); self.put('hosts', h['host_key'], h); self.notify(h)

    def assert_control(self, tid, run_id=None, epoch=None, require_fence=False):
        if not self.row('tasks', tid): return
        t = self.task(tid); h = self.data('hosts', t['host_key'])
        r = self.data('runs', h['active_run_id']) if h['active_run_id'] else None
        if h['active_task_id'] != tid or not r or r['state'] != 'active':
            raise ValueError('task is not active; historical and suspended tasks are read-only')
        if require_fence and (run_id != r['run_id'] or epoch != r['epoch']):
            raise ValueError('stale or missing run_id/epoch; query hl_progress')

    def operator_workflow(self,tid,op,body):
        if body.get('recorded_only') is True:raise ValueError('recorded_reader_cannot_control')
        request=body.get('request_id');intent=dict(task_id=tid,operation=op,body=body)
        if not isinstance(request,str) or not 1<=len(request)<=128:raise ValueError('request_id_required')
        with self.tx():
            prior=self.replay('workflow:'+request,intent)
            if prior:
                self.assert_control(tid,body.get('run_id'),body.get('epoch'),True)
                return prior
            self.assert_control(tid,body.get('run_id'),body.get('epoch'),True)
            task=self.task(tid);h=self.data('hosts',task['host_key'])
            if type(body.get('expected_binding_revision')) is not int or body['expected_binding_revision']!=h['binding_revision']:raise ValueError('stale_or_missing_expected_binding_revision')
            if op=='configure':result=self.store.planning.configure(tid,body.get('max_steps',5),body.get('discovery_budget',5))
            elif op=='decide':
                if body.get('decision_id')!=request:raise ValueError('decision_id_must_equal_request_id')
                cid=body.get('checkpoint_id');was_decided=request in (self.store.planning.get(tid) or {}).get('decisions',{})
                waiter=self.store.has_active_waiter(tid,str(cid or ''))
                result=self.store.planning.decide(tid,cid,body.get('plan_revision'),body.get('action'),request,body.get('one_shot',''),body.get('persistent'),body.get('revoke'))
                if not was_decided:
                    wake=self.maybe_wakeup_after_decision(tid,cid,body.get('action'),had_active_waiter=waiter,request_id='decision:'+tid+':'+request)
                    if wake:result=dict(result,wakeup_delivery=wake)
            else:raise ValueError('unknown_operator_workflow')
            h['binding_revision']+=1;self.put('hosts',h['host_key'],h);self.notify(h)
            result=dict(result,binding_revision=h['binding_revision'],request_id=request)
            self.remember('workflow:'+request,intent,result);return result

    def operator_delete(self,tid,body):
        if body.get('recorded_only') is True:raise ValueError('recorded_reader_cannot_control')
        request=body.get('request_id');intent=dict(task_id=tid,operation='delete',body=body)
        if not isinstance(request,str) or not 1<=len(request)<=128:raise ValueError('request_id_required')
        with self.tx():
            prior=self.replay('delete:'+request,intent)
            if prior:return prior
            t=self.task(tid);h=self.data('hosts',t['host_key'])
            for key,want in (('expected_binding_revision',h['binding_revision']),('expected_epoch',h['activation_epoch']),('expected_run_id',h['active_run_id'])):
                if key not in body or type(body[key]) is not type(want) or body[key]!=want:raise ValueError('stale_or_missing_'+key)
            result=self.delete_task(tid,force=body.get('force') is True)
            self.remember('delete:'+request,intent,result);return result

    def action(self, tid, action, request_id, expected_binding_revision, expected_run_id=None):
        if action not in ('start', 'pause', 'suspend', 'resume', 'finish', 'stop'): raise ValueError('unknown task action')
        intent = dict(task=tid, action=action, revision=expected_binding_revision, run=expected_run_id)
        with self.tx():
            replay = self.replay(request_id, intent)
            if replay: return replay
            t = self.task(tid); h = self.data('hosts', t['host_key'])
            if h['binding_revision'] != expected_binding_revision: raise ValueError('stale binding revision')
            queued = None
            if action in ('start','resume'):
                if t.get('branch_build_request_id'):
                    guard=getattr(self,'branch_start_guard',None)
                    if not guard:raise ValueError('branch_start_requires_current_builder_reload_server')
                    guard(tid)
                if (t.get('origin_task_id') or t.get('branch_source')) and h.get('namespace')=='branch':
                    raise ValueError('bind this branch to a real dsh host before starting')
                if t['lifecycle'] != ('draft' if action=='start' else 'suspended'): raise ValueError('task cannot '+action)
                if h['active_task_id'] or h['pending_task_id']: raise ValueError('host has another active/pending task')
                t['lifecycle'] = 'open'
                self.arm(h, t)
                queued = self.queue_delivery(h,t,t['objective'] if action=='start' else '继续当前观测任务：'+t['objective']+'。先核对当前工作区并提交修订计划。')
            elif t['lifecycle']=='draft' and action in ('stop','finish') and (h['active_task_id'] or h['pending_task_id']) != tid:
                t['lifecycle']='stopped' if action=='stop' else 'completed'
                t['close_reason']=action
                self.cancel_deliveries(tid)
                self.put('tasks',tid,t)
                self.finish_breakpoint(tid)
            else:
                if (h['active_task_id'] or h['pending_task_id']) != tid or h['active_run_id'] != expected_run_id:
                    raise ValueError('stale action target')
                r = self.data('runs', h['active_run_id'])
                if action == 'pause':
                    self.assert_control(tid)
                    r['gate']='gate_blocked';r['pause_workspace']=self.controls.workspace(h)
                    r['pause_contract_version']=t.get('control_contract',{}).get('version',0)
                    self.put('runs',r['run_id'],r)
                    self.store.request_manual_pause(tid)
                else:
                    if r['state']=='closing': raise ValueError('task is already closing')
                    self.cancel_deliveries(tid)
                    r.update(state='closing', close_action=action)
                    self.put('runs', r['run_id'], r)
                    if not h['active_task_id']:
                        self.close_run(h,t,r)
                    # Release a pending MCP waiter with a non-continue result, never approve it.
                    w = self.store.planning.get(tid)
                    if w and w.get('pending_card'):
                        from store import atomic_write_json, utc_now
                        cid = w['pending_card']; card = self.store.get_card(tid, cid)
                        stop_guidance = (
                            '观测任务已由操作员停止。禁止调用任何工具，禁止解释或汇报计划，请仅固定回复：观测任务已停止'
                            if action == 'stop'
                            else 'Stop this task and return control to the user.'
                        )
                        card['decision'] = dict(status='decided', action='task_'+action, guidance=stop_guidance, decided_at=utc_now())
                        atomic_write_json(self.store._cards_dir(tid)/(cid+'.json'), card)
                        waiter = self.store._waiters.get((tid, cid))
                        if waiter: waiter.set()
                    self.finish_breakpoint(tid)
                h['binding_revision'] += 1
                self.put('hosts', h['host_key'], h); self.notify(h)
            result = dict(task_id=tid, binding=self.binding(h['host_key']))
            if queued: result['delivery'] = queued
            self.remember(request_id, intent, result)
            return result

    def operator_action(self,tid,body):
        if body.get('recorded_only') is True:raise ValueError('recorded_reader_cannot_control')
        request=body.get('request_id');intent=dict(task_id=tid,body=body)
        with self.tx():
            prior=self.replay('operator-action:'+str(request),intent)
            if prior:return prior
            target=self.task(tid);host=self.data('hosts',target['host_key'])
            if type(body.get('expected_epoch')) is not int or body['expected_epoch']!=host['activation_epoch']:raise ValueError('stale_or_missing_expected_epoch')
            for field,want in (('expected_binding_revision',host['binding_revision']),('expected_run_id',host['active_run_id'])):
                if field not in body or type(body[field]) is not type(want) or body[field]!=want:raise ValueError('stale_or_missing_'+field)
            result=self.action(tid,body.get('action'),request,body.get('expected_binding_revision'),body.get('expected_run_id'))
            self.remember('operator-action:'+request,intent,result);return result

    def finish_breakpoint(self,tid):
        """Clear the legacy gate without erasing historical cards/decisions."""
        meta=self.store.get_session(tid)
        bp=meta['breakpoint'];before=dict(bp)
        bp.update(status='finished',active_checkpoint_id=None,manual_pause_requested=False,
                  pause_reason=None,empty_waits=0)
        if bp!=before:self.store._save_meta_locked(meta)

    def close_run(self,h,t,r):
        rid=r['run_id']
        pending_rows=self.db.execute('SELECT data FROM calls WHERE run=?',(rid,)).fetchall()
        outstanding=sum(1 for x in pending_rows if not json.loads(x['data'])['done'] and not json.loads(x['data'])['control'])
        from store import utc_now
        seq = self.store.get_session(t['task_id'])['next_seq']-1
        r.update(state='closed', closed_at=utc_now(), end_anchor=dict(kind='bridge',seq=seq), unconfirmed_results=outstanding)
        r['trace_segments'].append(dict(source='bridge', task_id=t['task_id'], start=r['start_anchor'], end=r['end_anchor']))
        t.update(lifecycle={'suspend':'suspended','finish':'completed','stop':'stopped'}[r['close_action']], close_reason=r['close_action'])
        self.frozen_verification.freeze(h,t,r)
        self.put('runs', rid, r); self.put('tasks', t['task_id'], t)
        self.finish_breakpoint(t['task_id'])
        h.update(active_task_id=None, pending_task_id=None, active_run_id=None)
        h['binding_revision'] += 1; self.notify(h)

    def acknowledge(self, host_key, revision, busy, runtime_id):
        if type(busy) is not bool or not isinstance(runtime_id, str) or not runtime_id:
            raise ValueError('busy boolean and runtime_id required')
        with self.tx():
            h = self.data('hosts', host_key)
            if revision != h['binding_revision']: raise ValueError('stale host acknowledgement')
            # One live runtime owns an active task binding. A dead process's stale lease or an idle host can be taken over immediately.
            old_rt = h.get('runtime_id')
            if h.get('active_run_id') and (old_rt not in (None,runtime_id) or h.get('busy') is True and not busy):
                for row in self.db.execute('SELECT id,data FROM calls WHERE run=?',(h['active_run_id'],)).fetchall():
                    call=json.loads(row['data'])
                    if not call['done'] and not call.get('control'):
                        call.update(unconfirmed_inflight=True,reconciliation='host_idle_or_runtime_changed_not_tool_success')
                        self.put('calls',row['id'],call)
            has_task = bool(h.get('active_task_id') or h.get('pending_task_id'))
            if old_rt not in (None, runtime_id) and old_rt in self._live_runtimes and has_task and time.time()-h.get('connected_at', 0)<30:
                raise ValueError('another runtime owns this host')
            self._live_runtimes.add(runtime_id)
            h.update(busy=busy, runtime_id=runtime_id, connected_at=time.time(), applied_revision=revision)
            rid = h['active_run_id']
            if rid:
                r = self.data('runs', rid); t = self.task(r['task_id'])
                if r['state']=='pending' and not busy:
                    current = self.store.capture_workspace_snapshot(h['workspace_dir'])
                    prior = t.get('baseline')
                    digest=hashlib.sha256(encode(current.get('files',{})).encode()).hexdigest()
                    changed = bool(prior and prior.get('digest') != digest)
                    from store import atomic_write_json
                    manifest_path=self.store._snapshots_dir(t['task_id'])/rid/'manifest.json'
                    atomic_write_json(manifest_path,current)
                    r['snapshot_ref']=str(manifest_path)
                    t.update(baseline=dict(digest=digest,available=current.get('available',False)), baseline_changed=changed, lifecycle='open')
                    w = self.store.planning.get(t['task_id'])
                    if w['revision']:
                        w.update(phase='revising', pending_card=None, review_after_revision=True, active_step_ids=[])
                        meta = self.store.get_session(t['task_id']); meta['workflow']=w
                        self.store._save_meta_locked(meta)
                    meta = self.store.get_session(t['task_id'])
                    meta['breakpoint'].update(status='running',manual_pause_requested=False,active_checkpoint_id=None,pause_reason=None)
                    self.store._save_meta_locked(meta)
                    r.update(state='active', start_anchor=dict(kind='bridge', seq=self.store.get_session(t['task_id'])['next_seq']))
                    h.update(active_task_id=t['task_id'], pending_task_id=None)
                    self.put('tasks', t['task_id'], t); self.put('runs', rid, r)
                    h['binding_revision'] += 1; self.notify(h)
                elif r['state']=='closing' and not busy:
                    self.close_run(h,t,r)
            self.put('hosts', host_key, h)
            return self.binding(host_key)

    def pre(self, body):
        result=self._pre(body)
        if result.get('task_id') and result.get('allow'):
            self.verification.before(result['host_key'],body['call_id'],body)
        return result

    def _pre(self, body):
        from store import bare_tool_name, classify_tool
        host = self.register(body.get('external_session_id'), body.get('namespace', 'desktop'), body.get('workspace_dir'))
        call = body.get('call_id')
        if not isinstance(call, str) or not 1<=len(call)<=256: raise ValueError('call_id required')
        cid = host['host_key']+':'+call
        with self.tx():
            old = self.row('calls', cid)
            fingerprint = hashlib.sha256(encode([body.get('tool_name'), body.get('tool_input')]).encode()).hexdigest()
            if old:
                d = json.loads(old['data'])
                if d['fingerprint']!=fingerprint: raise ValueError('call_id collision')
                return d['pre']
            b = self.binding(host['host_key']); h=b['host']; tid=h['active_task_id']; r=b['run']
            base = dict(host_key=h['host_key'], task_id=tid, run_id=h['active_run_id'], epoch=h['activation_epoch'])
            control = classify_tool(body.get('tool_name',''), ())=='humanloop'
            if b['mode'] in ('inactive','pending'):
                result = dict(allow=True, workflow=None, decision='allow', **base)
            elif b['mode']!='active':
                stop_reason = (
                    '观测任务已由操作员停止。禁止调用任何工具，请立刻结束本轮并仅固定回复：观测任务已停止'
                    if r and r.get('close_action') == 'stop'
                    else 'HumanLoop closing: stop this task; wait for host idle boundary.'
                )
                result = dict(allow=control, decision='allow' if control else 'block', workflow=b['workflow'], conclude_turn=True, reason=stop_reason, **base)
            else:
                boundary=self.controls.boundary(b['task'],h,body.get('tool_name',''),body.get('tool_input')) if not control else None
                if not control and (r.get('gate')=='gate_blocked' or boundary):
                    result=dict(allow=False,decision='block',reason=boundary or 'operator_pause_gate_blocked')
                else:result = self.store.handle_pre_tool(session_id=tid, tool_name=body.get('tool_name',''), tool_input=body.get('tool_input'))
                result.update(base, workflow=self.store.planning.context(tid))
            bare=bare_tool_name(body.get('tool_name',''))
            args=body.get('tool_input') or {}
            if tid and control and bare in ('hl_attach','hl_plan','hl_checkpoint','hl_progress','hl_wait_decision','hl_architecture'):
                if not isinstance(args,dict) or args.get('session_id')!=tid:
                    result.update(allow=False,decision='block',reason='Use the active session_id='+tid+' from HumanLoop context; do not create a legacy alias.')
            d = dict(fingerprint=fingerprint, tool_name=body.get('tool_name'), control=control, done=not result['allow'], pre=result,
                     tool_input={k:args[k] for k in ('path','file_path','filename','target','destination','source') if isinstance(args,dict) and isinstance(args.get(k),str)},
                     tool_input_kind='structured_paths_only_not_full_arguments',
                     dsh_call_id=body.get('dsh_call_id'), correlation=body.get('correlation','native' if body.get('dsh_call_id') else 'plugin-generated'))
            # Free chat is not retained as a task or evidence record.
            if tid:
                if result['allow'] and not control and classify_tool(body.get('tool_name',''), ())!='readonly':
                    task=self.task(tid);task['evidence_revision']=task.get('evidence_revision',0)+1
                    d['evidence_revision']=task['evidence_revision']
                    self.put('tasks',tid,task)
                self.db.execute('INSERT INTO calls VALUES (?,?,?,?,?,?)', (cid,h['host_key'],tid,h['active_run_id'],h['activation_epoch'],encode(d)))
            return result

    def post(self, body):
        result=self._post(body)
        if result.get('recorded'):
            self.verification.finish(body.get('host_key',''),body.get('call_id',''))
        return result

    def _post(self, body):
        cid = body.get('host_key','')+':'+str(body.get('call_id',''))
        with self.tx():
            row = self.row('calls', cid)
            if not row: return dict(recorded=False, reason='unobserved or unknown call')
            d = json.loads(row['data'])
            if d['done']: return dict(recorded=True, duplicate=True)
            if not d['pre']['allow']: return dict(recorded=False, reason='denied call')
            d.update(done=True, result=body.get('tool_response'))
            self.put('calls',cid,d)
            if row['task']:
                # A closed run gets evidence only, not counters in a resumed run.
                h = self.data('hosts',row['host'])
                if h['active_run_id']==row['run']:
                    self.store.handle_post_tool(session_id=row['task'], tool_name=d['tool_name'], tool_response=body.get('tool_response'))
                else:
                    self.store.append_event(row['task'],'late_tool_result',dict(run_id=row['run'],epoch=row['epoch'],call_id=cid,result=body.get('tool_response')))
            return dict(recorded=True, task_id=row['task'], run_id=row['run'])

    def export(self, tid):
        with self.store.lock:
            t=self.task(tid)
            calls=self.db.execute('SELECT id,run,epoch,data FROM calls WHERE task=? ORDER BY rowid',(tid,)).fetchall()
            return dict(task=t, workflow=self.store.planning.get(tid), runs=[self.data('runs',rid) for rid in t['run_ids']],
                        contextual_input_refs=t['contextual_input_refs'], calls=[dict(call_id=c['id'],run_id=c['run'],epoch=c['epoch'],**json.loads(c['data'])) for c in calls],
                        evidence_scope='Bridge summaries and snapshot references, not guaranteed full native reasoning/diffs')

    def adopt_branch(self, child_sid, parent_sid, checkpoint_id, frozen_context=None):
        with self.tx():
            if self.row('tasks',child_sid): return self.task(child_sid)
            meta=self.store.get_session(child_sid)
            frozen=self.store.frozen_checkpoint_context(parent_sid, checkpoint_id) if frozen_context is None else None
            context=copy.deepcopy(frozen_context) if frozen_context is not None else frozen.get('context')
            if not context: raise ValueError('missing frozen continuation context')
            host=self.register('branch-unbound-'+child_sid, 'branch', meta['workspace_dir'], meta['title'])
            task=dict(task_id=child_sid,host_key=host['host_key'],title=meta['title'],objective=context.get('objective',''),lifecycle='draft',
                      run_ids=[],contextual_input_refs=copy.deepcopy(context.get('contextual_input_refs', [])),origin_task_id=parent_sid,origin_checkpoint_id=checkpoint_id,
                      source_freeze_status=frozen['status'] if frozen else 'ready_with_limitations',
                      continuation_request_id=meta.get('continuation_request_id'))
            self.db.execute('INSERT INTO tasks VALUES (?,?,?,?,?)',(child_sid,host['host_key'],encode(task),encode(meta.get('workflow')),encode(meta['breakpoint'])))
            return task

    def bind_branch(self, tid, target_host, request_id, expected_binding_revision):
        from pathlib import Path
        intent=dict(action='bind_branch',task=tid,host=target_host,revision=expected_binding_revision)
        with self.tx():
            prior=self.replay(request_id,intent)
            if prior:return prior
            t=self.task(tid);h=self.data('hosts',target_host)
            if not (t.get('origin_task_id') or t.get('branch_source')) or t['run_ids'] or t['lifecycle'] not in ('draft','suspended'):
                raise ValueError('only an unstarted cold branch can bind a new host')
            if t.get('branch_build_request_id'):
                guard=getattr(self,'branch_start_guard',None)
                if not guard:raise ValueError('branch_bind_requires_current_builder')
                guard(tid)
            if h['binding_revision']!=expected_binding_revision or h['active_task_id'] or h['pending_task_id']:
                raise ValueError('target host binding changed or is occupied')
            ws=self.store.get_session(tid)['workspace_dir']
            if not h.get('workspace_dir') or Path(ws).resolve()!=Path(h['workspace_dir']).resolve():
                raise ValueError('open the isolated branch workspace in dsh and select that host')
            t['host_key']=target_host
            self.db.execute('UPDATE tasks SET host=?,data=? WHERE id=?',(target_host,encode(t),tid))
            result=dict(task_id=tid,host_key=target_host,binding_revision=h['binding_revision'])
            self.remember(request_id,intent,result);return result

    def operation(self, request_id):
        row=self.row('operations',request_id)
        if not row:raise KeyError('operation not found')
        result=json.loads(row['data']);intent=json.loads(row['intent'])
        if result.get('task_id'):
            tid=result['task_id']
            t=self.task(tid);result=dict(result,current_binding=self.binding(t['host_key']))
            original=result.get('binding',{}).get('host',{}).get('active_run_id')
            run=self.data('runs',original) if original else None
            if intent['action']=='create' and not intent.get('activate',True):
                pending=False
            else:
                pending=bool(run and (run['state']=='pending' if intent['action'] in ('create','start','resume') else run['state']=='closing'))
            result['operation_state']='pending' if pending else 'applied'
            result['delivery']=self.latest_delivery(tid)
        return result

    def migration_report(self):
        # Read-only: ambiguous legacy boundaries are never automatically activated.
        return dict(dry_run=True,legacy=[dict(session_id=s['session_id'],external_session_id=s.get('external_session_id'),boundary='unknown',activation='manual only')
                                       for s in self.store.list_sessions() if not s.get('task_id')])

    def migrate(self, session_ids, request_id):
        if not isinstance(session_ids,list) or not 1<=len(session_ids)<=100 or any(not isinstance(x,str) for x in session_ids):
            raise ValueError('session_ids must be a list of 1..100 IDs')
        intent=dict(action='migrate',session_ids=session_ids)
        with self.tx():
            prior=self.replay(request_id,intent)
            if prior:return prior
            records=[]
            for sid in session_ids:
                if self.row('tasks',sid):continue
                meta=self.store.get_session(sid)
                if not meta.get('workflow'):raise ValueError('legacy record has no plan: '+sid)
                h=self.register(meta.get('external_session_id') or 'legacy-'+sid,workspace_dir=meta.get('workspace_dir'),title=meta.get('title'))
                t=dict(task_id=sid,host_key=h['host_key'],title=meta['title'],objective=meta['title'],lifecycle='suspended',run_ids=[],
                       contextual_input_refs=[],legacy_boundary='unknown',created_at=meta.get('created_at'),close_reason='legacy import')
                self.db.execute('INSERT INTO tasks VALUES (?,?,?,?,?)',(sid,h['host_key'],encode(t),encode(meta['workflow']),encode(meta['breakpoint'])))
                records.append(sid)
            result=dict(migrated=records,activated=False,boundary='unknown')
            self.remember(request_id,intent,result)
            return result

    def is_task(self, tid):
        with self.store.lock:
            return bool(self.row('tasks', tid))

    def maybe_wakeup_after_decision(self, tid, cid, action, had_active_waiter=False, request_id=None):
        if had_active_waiter or action not in ('continue', 'revise_continue', 'revise_review'):
            return None
        with self.tx():
            if not self.row('tasks', tid):
                return None
            t = self.task(tid)
            h = self.data('hosts', t['host_key'])
            b = self.binding(h['host_key'])
            if h.get('active_task_id') != tid or b['mode'] != 'active':
                return None
            cid_label = cid or '当前检查点'
            if action == 'continue':
                text = f"HumanLoop 审批通过（{cid_label}，决策：直接放行）。请调用 hl_progress(session_id='{tid}') 读取最新状态并按已批准的主计划继续执行。"
            elif action == 'revise_continue':
                text = f"HumanLoop 审批完成（{cid_label}，决策：带指导重规划后执行）。请先调用 hl_progress(session_id='{tid}') 读取人工指导，再提交修订后的 hl_plan 并继续执行。"
            else:
                text = f"HumanLoop 审批完成（{cid_label}，决策：带指导重规划后复核）。请先调用 hl_progress(session_id='{tid}') 读取人工指导，再提交修订后的 hl_plan 等待复核。"
            return self.queue_delivery(h, t, text,request_id=request_id)

    def latest_delivery(self, tid):
        row=self.db.execute('SELECT data FROM deliveries WHERE task=? ORDER BY rowid DESC LIMIT 1',(tid,)).fetchone()
        return json.loads(row['data']) if row else None

    def queue_delivery(self,h,t,text,request_id=None):
        if request_id:
            prior=self.db.execute('SELECT data FROM deliveries WHERE request_id=?',(request_id,)).fetchone()
            if prior:
                d=json.loads(prior['data'])
                if d['task_id']!=t['task_id'] or d['text']!=text:raise ValueError('delivery request_id collision')
                return d
        from contracts import gate_version
        d=dict(delivery_id='msg-'+uuid.uuid4().hex,task_id=t['task_id'],host_key=h['host_key'],contract_version=t.get('control_contract',{}).get('version',0),gate_revision=gate_version(t),
               run_id=h['active_run_id'],epoch=h['activation_epoch'],text=text,status='queued',created_at=time.time(),request_id=request_id)
        self.db.execute('INSERT INTO deliveries(id,host,task,data,request_id) VALUES (?,?,?,?,?)',(d['delivery_id'],h['host_key'],t['task_id'],encode(d),request_id))
        self.notify(h)
        return d

    def cancel_deliveries(self,tid):
        for row in self.db.execute('SELECT id,data FROM deliveries WHERE task=?',(tid,)).fetchall():
            d=json.loads(row['data'])
            if d['status']=='queued':
                d['status']='cancelled';self.put('deliveries',row['id'],d)

    def delivery(self,host_key,runtime_id,delivery_id=None,status=None,error=None):
        with self.tx():
            h=self.data('hosts',host_key)
            if h.get('runtime_id')!=runtime_id or time.time()-h.get('connected_at',0)>30:
                raise ValueError('host runtime lease expired')
            if delivery_id:
                d=self.data('deliveries',delivery_id)
                if d['host_key']!=host_key or d.get('runtime_id')!=runtime_id:raise ValueError('delivery owner mismatch')
                if d['status'] not in ('dispatching','delivered','uncertain'):raise ValueError('delivery not claimed')
                if status not in ('delivered','uncertain','cancelled'):raise ValueError('invalid delivery status')
                if d['status']=='delivered':return dict(delivery=d)
                d.update(status=status,settled_at=time.time(),error=str(error)[:2000] if error else None)
                self.put('deliveries',delivery_id,d);self.notify(h)
                return dict(delivery=d)
            b=self.binding(host_key)
            if b['mode']!='active' or h['applied_revision']!=h['binding_revision'] or h.get('busy'):
                return dict(delivery=None)
            if b['run'].get('gate')=='gate_blocked':return dict(delivery=None)
            rows=self.db.execute('SELECT data FROM deliveries WHERE host=? ORDER BY rowid',(host_key,)).fetchall()
            for row in rows:
                d=json.loads(row['data'])
                if d['status']!='queued' or d['run_id']!=h['active_run_id']:continue
                t=self.task(d['task_id'])
                from contracts import gate_version
                if d.get('gate_revision',d.get('contract_version',0))!=gate_version(t) or d['epoch']!=h['activation_epoch']:
                    d.update(status='cancelled',cancel_reason='stale_contract_or_epoch');self.put('deliveries',d['delivery_id'],d);continue
                d.update(status='dispatching',runtime_id=runtime_id,claimed_at=time.time())
                self.put('deliveries',d['delivery_id'],d)
                return dict(delivery=d)
            return dict(delivery=None)

    def delete_task(self, tid, force=False):
        import shutil
        with self.tx():
            t = self.task(tid)
            h = self.data('hosts', t['host_key'])
            owned = h['active_task_id'] == tid or h['pending_task_id'] == tid
            if owned and not force:
                raise ValueError('任务正在占用宿主；请先退出观测或使用强制退出并删除')
            if owned:
                self.cancel_deliveries(tid)
                w = self.store.planning.get(tid)
                if w and w.get('pending_card'):
                    from store import atomic_write_json, utc_now
                    cid = w['pending_card']
                    try:
                        card = self.store.get_card(tid, cid)
                        card['decision'] = dict(status='decided', action='task_deleted', guidance='Task was deleted; return control to the user.', decided_at=utc_now())
                        atomic_write_json(self.store._cards_dir(tid)/(cid+'.json'), card)
                    except KeyError:
                        pass
                    waiter = self.store._waiters.get((tid, cid))
                    if waiter: waiter.set()
                h.update(active_task_id=None, pending_task_id=None, active_run_id=None)
                h['binding_revision'] += 1
                self.put('hosts', h['host_key'], h)
                self.notify(h)
            self.db.execute('DELETE FROM deliveries WHERE task=?', (tid,))
            self.db.execute('DELETE FROM verification_source_links WHERE run IN (SELECT run FROM frozen_verification WHERE task=?)',(tid,))
            self.db.execute('DELETE FROM frozen_verification WHERE task=?',(tid,))
            self.db.execute('DELETE FROM calls WHERE task=?', (tid,))
            self.db.execute('DELETE FROM runs WHERE task=?', (tid,))
            self.db.execute('DELETE FROM tasks WHERE id=?', (tid,))
            for table in ('contract_versions','contract_items','contract_drafts','contract_questions','verification_tickets','verification_receipts','assistant_jobs','assistant_settings','decision_contexts','architecture_cards','code_review_contexts'):
                if table=='assistant_jobs':
                    for row in self.db.execute('SELECT id FROM assistant_jobs WHERE task=?',(tid,)).fetchall():
                        self.db.execute('DELETE FROM assistant_usage WHERE job=?',(row['id'],))
                self.db.execute('DELETE FROM '+table+' WHERE task=?',(tid,))
            sdir = self.store.sessions_dir / tid
            try:
                if sdir.exists() and sdir.resolve().parent == self.store.sessions_dir.resolve():
                    shutil.rmtree(sdir)
            except OSError:
                pass
            return dict(deleted=True, task_id=tid, host_key=h['host_key'], released_host=owned)
