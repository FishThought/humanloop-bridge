"""Versioned, operator-approved planning windows. All mutations share the store lock."""
from __future__ import annotations
import copy
import re
import threading
import uuid


def task_atomic(fn):
    def wrapped(self, sid, *args, **kwargs):
        runtime = getattr(self.store, 'tasks', None)
        if self.store.get_session(sid).get('construction_pending'):
            raise ValueError('continuation construction is not registered')
        if runtime and runtime.row('tasks', sid):
            with runtime.tx():
                row = runtime.row('tasks', sid)
                active = kwargs.get('active_step_ids', args[1] if len(args)>1 else None)
                acks = kwargs.get('ack_ids', args[2] if len(args)>2 else None)
                readonly = fn.__name__ == 'progress' and active is None and not acks
                if not readonly and not (fn.__name__ == 'configure' and not row['workflow']):
                    runtime.assert_control(sid)
                return fn(self, sid, *args, **kwargs)
        return fn(self, sid, *args, **kwargs)
    return wrapped


class Planning:
    def __init__(self, store):
        self.store = store

    def get(self, sid):
        return copy.deepcopy(self.store.get_session(sid).get('workflow'))

    def save(self, meta, w):
        meta['workflow'] = w
        self.store._save_meta_locked(meta)

    def context(self, sid):
        w = self.get(sid)
        if not w:
            return None
        context = dict(
            phase=w['phase'], revision=w['revision'], approved_revision=w['approved_revision'],
            window=w['window'], max_steps=w['max_steps'], steps=w['steps'], active_step_ids=w['active_step_ids'],
            pending_card=w['pending_card'], guidance=[g for g in w['guidance'] if g['active'] and (g['scope'] != 'once' or not g['acknowledged'])],
            instruction='先用 hl_plan 提交1至max_steps步主计划；等待人工批准。可选用hl_architecture另交三行架构附件，不适用须写理由，不代替审批。修改后继续也须先提交新规划。按步骤ID汇报，每次hl_checkpoint可更新多步。一次性指导执行后用hl_progress ack_ids确认。')
        runtime = getattr(self.store, 'tasks', None)
        if runtime and runtime.row('tasks', sid):
            task = runtime.task(sid); host = runtime.data('hosts', task['host_key'])
            run=runtime.data('runs',task['run_ids'][-1]) if task['run_ids'] else None
            context.update(session_id=sid, task_id=sid, objective=task['objective'], run_id=run['run_id'] if run else None, epoch=run['epoch'] if run else None)
            if hasattr(runtime,'contracts'):
                context['formal_contract']=runtime.contracts.current(sid)
            if hasattr(runtime,'reviews'):
                attachment=runtime.reviews.architecture(sid)['current']
                if attachment:context['architecture_card']=attachment
        return context
    
    @task_atomic
    def configure(self, sid, max_steps=5, discovery_budget=5):
        if type(max_steps) is not int or not 1 <= max_steps <= 20:
            raise ValueError('max_steps must be 1..20')
        if type(discovery_budget) is not int or not 0 <= discovery_budget <= 50:
            raise ValueError('discovery_budget must be 0..50')
        with self.store.lock:
            meta = self.store.get_session(sid)
            if meta.get('workflow'):
                w = copy.deepcopy(meta['workflow'])
                if len(w['steps']) > max_steps:
                    raise ValueError('new limit is smaller than the current window')
                w.update(max_steps=max_steps, discovery_budget=discovery_budget)
                self.save(meta, w)
                return w
            w = dict(enabled=True, phase='awaiting_plan', revision=0, approved_revision=0,
                     window=1, max_steps=max_steps, discovery_budget=discovery_budget,
                     discovered=0, admitted_ops=0, steps=[], plans=[], batches=[], active_step_ids=[],
                     pending_card=None, guidance=[], decisions={}, used_ids=[], review_after_revision=True)
            self.save(meta, w)
            self.store.append_event(sid, 'workflow_enabled', {'max_steps': max_steps})
            return copy.deepcopy(w)

    def state(self, sid):
        meta = self.store.get_session(sid)
        w = meta.get('workflow')
        if not w:
            raise ValueError('Enable managed planning in the UI first')
        return meta, copy.deepcopy(w)

    def gate(self, sid, name, category):
        """Invoked inside pre-tool lock; admission counts are reserved before dispatch."""
        meta = self.store.get_session(sid)
        w = meta.get('workflow')
        if not w:
            return None
        controls = {'hl_attach', 'hl_plan', 'hl_checkpoint', 'hl_progress', 'hl_guidance_ack',
                    'hl_wait_decision', 'hl_branch_context', 'hl_architecture'}
        if name in controls:
            return True, ''
        if name in {'subagent', 'subagent_fork', 'delegate', 'run_agent'}:
            return False, 'Managed subagent policy is not enabled. Continue in this controlled session.'
        allow = False
        if w['phase'] == 'awaiting_plan' and name in {'read', 'glob', 'grep', 'read_file'}:
            if w['discovered'] < w['discovery_budget'] and not meta['breakpoint'].get('manual_pause_requested'):
                w['discovered'] += 1
                allow = True
        elif w['phase'] == 'running':
            bp = meta['breakpoint']
            if bp.get('manual_pause_requested') or bp.get('status') in ('must_checkpoint', 'paused'):
                w['phase'] = 'checkpoint_required'
            elif bp.get('mode') == 'auto_step' and category != 'readonly' and w['admitted_ops'] >= bp.get('max_ops_without_card', 15):
                w['phase'] = 'checkpoint_required'
            else:
                allow = True
                if category != 'readonly':
                    w['admitted_ops'] += 1
        self.save(meta, w)
        return allow, '' if allow else ("HumanLoop managed gate: session_id='%s', phase=%s, revision=%s. "
            "Submit hl_plan (1..%s steps) or hl_checkpoint with plan_revision and updates; await operator approval. "
            "Shell and write tools remain locked. Read control state with hl_progress." %
            (sid, w['phase'], w['revision'], w['max_steps']))

    @task_atomic
    def plan(self, sid, steps, base_revision, next_window=False, reason=''):
        with self.store.lock:
            meta, w = self.state(sid)
            if type(base_revision) is not int or base_revision != w['revision']:
                raise ValueError('stale plan revision')
            if w['pending_card']:
                raise ValueError('pending approval must be decided before submitting another plan')
            if w['phase'] not in ('awaiting_plan', 'revising', 'running'):
                raise ValueError('plan submission is not allowed in this phase')
            if not isinstance(steps, list) or not 1 <= len(steps) <= w['max_steps']:
                raise ValueError('submit 1..max_steps top-level steps; do not truncate')
            if type(next_window) is not bool or not isinstance(reason, str) or len(reason) > 8000:
                raise ValueError('next_window must be boolean and reason at most 8000 characters')
            old = {x['step_id']: x for x in w['steps']}
            if next_window and (not old or any(x['status'] != 'completed' for x in old.values())):
                raise ValueError('complete the current window before opening the next')
            if next_window:
                w['window'] += 1
            ids = set()
            normalized = []
            for item in steps:
                if not isinstance(item, dict):
                    raise ValueError('each step must be an object')
                key = item.get('step_id', '')
                if not isinstance(key, str) or not re.fullmatch(r'S[1-9][0-9]*', key) or key in ids:
                    raise ValueError('unique stable step_id like S1 is required')
                if key in w['used_ids'] and (key not in old or next_window):
                    raise ValueError('retired step IDs cannot be reused')
                title, done = item.get('title', ''), item.get('done_when', '')
                if not isinstance(title, str) or not title.strip() or len(title) > 200 or not isinstance(done, str) or not done.strip() or len(done) > 1000:
                    raise ValueError('title and done_when are required (200/1000 characters max)')
                ids.add(key)
                normalized.append(dict(step_id=key, title=title, done_when=done,
                    status=old[key]['status'] if key in old and not next_window else 'pending'))
            auto = w['phase'] == 'revising' and not w['review_after_revision'] and not meta['breakpoint'].get('manual_pause_requested')
            w['revision'] += 1
            w['steps'] = normalized
            w['used_ids'] = sorted(set(w['used_ids']) | ids)
            w['active_step_ids'] = []
            w['plans'].append(dict(revision=w['revision'], window=w['window'], steps=copy.deepcopy(normalized), reason=reason))
            w['phase'] = 'running' if auto else 'awaiting_review'
            if auto:
                w['approved_revision'] = w['revision']
            self.save(meta, w)
            card, _ = self.store.submit_checkpoint(session_id=sid, title='主计划 v%s / 窗口 %s' % (w['revision'], w['window']),
                problem=reason or '提交主计划', plan='按已批准的步骤执行', blocking=not auto, _workflow_control=True)
            meta = self.store.get_session(sid)
            w['pending_card'] = None if auto else card['card_id']
            self.save(meta, w)
            self.freeze(sid, card['card_id'], w, 'plan')
            if self.store.tasks.is_task(sid):
                self.store.tasks.assistant.schedule(sid)
            return dict(session_id=sid, checkpoint_id=card['card_id'], workflow=w, waiting_human=not auto)

    def freeze(self, sid, cid, w, kind):
        from store import atomic_write_json
        from checkpoint_freeze import digest
        card = self.store.get_card(sid, cid)
        card['workflow_snapshot'] = copy.deepcopy(w)
        card['workflow_kind'] = kind
        # Approval may update workflow_snapshot for legacy UI. Continuation input
        # is sealed only once, after the submitting plan/batch is fully assembled.
        if card.get('continuation_freeze') and not card.get('freeze_finalized'):
            card['continuation_freeze']['workflow'] = copy.deepcopy(w)
            card['continuation_freeze_sha256'] = digest(card['continuation_freeze'])
            card['freeze_finalized'] = True
        atomic_write_json(self.store._cards_dir(sid) / (cid + '.json'), card)

    @task_atomic
    def progress(self, sid, revision=None, active_step_ids=None, ack_ids=None):
        with self.store.lock:
            meta, w = self.state(sid)
            if revision is not None and revision != w['revision']:
                raise ValueError('stale plan revision')
            if active_step_ids is not None:
                if w['phase'] != 'running':
                    raise ValueError('progress cannot unlock a paused workflow')
                self.validate_ids(w, active_step_ids)
                w['active_step_ids'] = list(dict.fromkeys(active_step_ids))
            if ack_ids:
                for gid in ack_ids:
                    entry = next((g for g in w['guidance'] if g['id'] == gid), None)
                    if not entry:
                        raise ValueError('unknown guidance ID')
                    entry['acknowledged'] = True
            self.save(meta, w)
            return dict(session_id=sid, workflow=w)

    def validate_ids(self, w, ids):
        known = {x['step_id'] for x in w['steps']}
        if not isinstance(ids, list) or any(x not in known for x in ids):
            raise ValueError('step ID is not in the current plan')

    @task_atomic
    def checkpoint(self, sid, revision, updates, active_step_ids=None, **kwargs):
        with self.store.lock:
            meta, w = self.state(sid)
            if revision != w['revision'] or w['phase'] not in ('running', 'checkpoint_required') or w['pending_card']:
                raise ValueError('checkpoint requires the current runnable plan; cannot bypass an approval')
            if not isinstance(updates, list) or not updates:
                raise ValueError('updates must include at least one step')
            if any(not isinstance(u, dict) for u in updates):
                raise ValueError('each update must be an object')
            ids = [u.get('step_id') for u in updates]
            self.validate_ids(w, ids)
            if len(set(ids)) != len(ids):
                raise ValueError('each step may appear once per batch')
            for u in updates:
                if u.get('status') not in ('pending', 'in_progress', 'completed', 'blocked', 'abandoned') or not isinstance(u.get('summary'), str) or not u['summary'].strip() or len(u['summary']) > 4000:
                    raise ValueError('valid status and summary are required')
            self.validate_ids(w, active_step_ids or [])
            for step in w['steps']:
                update = next((u for u in updates if u['step_id'] == step['step_id']), None)
                if update:
                    step['status'] = update['status']
            w['active_step_ids'] = active_step_ids or []
            kwargs.pop('blocking', None)
            card, _ = self.store.submit_checkpoint(session_id=sid, blocking=True, _workflow_control=True, **kwargs)
            w['batches'].append(dict(source_session_id=sid, checkpoint_id=card['card_id'], revision=revision, window=w['window'], updates=copy.deepcopy(updates)))
            w['phase'] = 'awaiting_review'
            w['pending_card'] = card['card_id']
            w['admitted_ops'] = 0
            meta = self.store.get_session(sid)
            self.save(meta, w)
            self.freeze(sid, card['card_id'], w, 'progress')
            return card['card_id']

    @task_atomic
    def decide(self, sid, cid, revision, action, decision_id, one_shot='', persistent=None, revoke=None):
        from store import atomic_write_json, utc_now
        if action not in ('continue', 'revise_continue', 'revise_review', 'abort') or not isinstance(decision_id, str) or not 1 <= len(decision_id) <= 128:
            raise ValueError('valid action and decision_id required')
        if not isinstance(one_shot, str) or (persistent is not None and (not isinstance(persistent, list) or any(not isinstance(x, str) for x in persistent))) or (revoke is not None and not isinstance(revoke, list)):
            raise ValueError('guidance must use a string and lists of strings')
        with self.store.lock:
            meta, w = self.state(sid)
            intent = dict(cid=cid, revision=revision, action=action, one_shot=one_shot, persistent=persistent, revoke=revoke)
            if decision_id in w['decisions']:
                if w['decisions'][decision_id] != intent:
                    raise ValueError('decision ID reused with different content')
                return self.store.get_card(sid, cid)
            if w['pending_card'] != cid or revision != w['revision'] or w['phase'] != 'awaiting_review':
                raise ValueError('stale approval target')
            for text, scope in [(one_shot, 'once')] + [(x, 'session') for x in (persistent or [])]:
                if text:
                    if not isinstance(text, str) or len(text) > 8000:
                        raise ValueError('guidance text must be at most 8000 characters')
                    w['guidance'].append(dict(id='g-'+uuid.uuid4().hex[:12], text=text, scope=scope, active=True, acknowledged=False))
            for gid in revoke or []:
                g = next((g for g in w['guidance'] if g['id'] == gid), None)
                if not g:
                    raise ValueError('unknown guidance to revoke')
                g['active'] = False
            w['decisions'][decision_id] = intent
            w['pending_card'] = None
            w['review_after_revision'] = action == 'revise_review'
            w['phase'] = 'stopped' if action == 'abort' else 'revising' if action.startswith('revise') else 'running'
            if action == 'continue':
                w['approved_revision'] = revision
                w['needs_plan_review'] = False
            meta['breakpoint'].update(status='finished' if action == 'abort' else 'running', active_checkpoint_id=None, manual_pause_requested=False, pause_reason=None)
            # Workflow approval does not silently bypass an operator's runtime gate.
            explicit_continue=False
            if self.store.tasks.is_task(sid):
                task=self.store.tasks.task(sid);host=self.store.tasks.data('hosts',task['host_key'])
                current=self.store.tasks.data('runs',host['active_run_id']) if host.get('active_run_id') else {}
                explicit_continue=current.get('gate')=='gate_blocked' and action!='abort'
                if explicit_continue:meta['breakpoint'].update(status='must_checkpoint',manual_pause_requested=True,pause_reason='审批已记录；仍需操作员显式继续实时闸门')
            self.save(meta, w)
            card = self.store.get_card(sid, cid)
            card['decision'] = dict(status='decided', action=action, guidance=one_shot,
                workflow_phase=w['phase'], decided_at=utc_now(),requires_explicit_continue=explicit_continue)
            atomic_write_json(self.store._cards_dir(sid) / (cid+'.json'), card)
            self.freeze(sid, cid, w, card.get('workflow_kind', 'progress'))
            self.store.append_event(sid, 'workflow_decision', intent)
            waiter = self.store._waiters.get((sid, cid))
            if waiter:
                waiter.set()
            return card

    def fork(self, child_sid, card):
        with self.store.lock:
            w = copy.deepcopy((card.get('continuation_freeze') or {}).get('workflow')
                              if card.get('continuation_freeze') else card.get('workflow_snapshot'))
            if not w:
                return
            w.update(phase='awaiting_review', pending_card=None, decisions={}, active_step_ids=[],
                     admitted_ops=0, discovered=0, approved_revision=0)
            # Parent's approval is never inherited. Child must submit its own plan for approval.
            w['phase'] = 'revising'
            w['review_after_revision'] = True
            for g in w['guidance']:
                if g['scope'] == 'once':
                    g['active'] = False
            meta = self.store.get_session(child_sid)
            if meta.get('branch_guidance'):
                w['guidance'].append(dict(id='g-'+uuid.uuid4().hex[:12], text=meta['branch_guidance'], scope='once', active=True, acknowledged=False))
            self.save(meta, w)
