"""Versioned operator contracts. Suggestions never acquire enforcement authority."""
import copy
import hashlib
import json
import os
import re
import uuid
from pathlib import Path


class ContractError(ValueError):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.status = status


def wire(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(wire(value).encode('utf-8')).hexdigest()


def gate_version(task):
    c = task.get('control_contract', {})
    return c.get('gate_revision', c.get('version', 0))


def safe_path(root, path, allow_external=False):
    if not isinstance(path, str) or not path.strip() or len(path) > 2048:
        raise ContractError('scope.invalid_path')
    base = Path(root).absolute()
    p = Path(os.path.abspath(os.path.join(str(base), path)))
    if not allow_external:
        try:
            p.relative_to(base)
        except ValueError:
            raise ContractError('scope.path_outside_workspace')
    for part in [p] + list(p.parents):
        if part.exists() or part.is_symlink():
            st = os.lstat(str(part))
            if part.is_symlink() or getattr(st, 'st_file_attributes', 0) & 0x400:
                raise ContractError('scope.links_not_allowed')
    return os.path.normcase(str(p))


class Contracts:
    def __init__(self, runtime):
        self.rt = runtime
        runtime.db.executescript('''
        CREATE TABLE IF NOT EXISTS contract_versions(task TEXT, version INTEGER, data TEXT NOT NULL,
          PRIMARY KEY(task,version));
        CREATE TABLE IF NOT EXISTS contract_items(task TEXT, version INTEGER, item TEXT, data TEXT NOT NULL,
          PRIMARY KEY(task,version,item));
        CREATE TABLE IF NOT EXISTS contract_drafts(id TEXT PRIMARY KEY, task TEXT, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS contract_questions(id TEXT PRIMARY KEY, task TEXT, data TEXT NOT NULL);
        ''')

    def current(self, tid):
        with self.rt.store.lock:
            t = self.rt.task(tid)
            version = t.get('control_contract', {}).get('version', 0)
            row = self.rt.db.execute('SELECT data FROM contract_versions WHERE task=? AND version=?', (tid, version)).fetchone()
            if row:
                return json.loads(row['data'])
            # Existing path rules retain effect, without inventing confirmed acceptance.
            paths=t.get('control_contract', {}).get('protected_paths', [])
            imported=self.normalize(tid,[dict(criterion_id='legacy-protected-paths',kind='deterministic_gate',text='既有受保护路径',scope=paths,check={'kind':'protected_paths'})]) if paths else []
            return dict(schema_revision=1, task_id=tid, version=version, gate_revision=gate_version(t),
                        status='legacy_import' if version else 'unconfirmed', objective=t['objective'],
                        original_objective=t.get('original_objective', t['objective']), items=imported,
                        protected_paths=paths)

    def get(self, tid):
        with self.rt.store.lock:
            current = self.current(tid)
            drafts = [json.loads(r['data']) for r in self.rt.db.execute('SELECT data FROM contract_drafts WHERE task=? ORDER BY rowid DESC LIMIT 20', (tid,)).fetchall()]
            versions = [json.loads(r['data']) for r in self.rt.db.execute('SELECT data FROM contract_versions WHERE task=? ORDER BY version DESC LIMIT 20', (tid,)).fetchall()]
            current_ids={x['criterion_id'] for x in current['items']}
            for version in versions:
                # Lifecycle is a projection; immutable signed version bodies are not rewritten.
                version['effective_status']=version['status'] if version['version']==current['version'] else 'superseded'
                version['revoked_item_ids']=[x['criterion_id'] for x in version['items'] if x['criterion_id'] not in current_ids]
            return dict(current=current, drafts=drafts, versions=versions,
                        capabilities=dict(deterministic_gate=['protected_paths'], evidence_check=['unittest_summary_v1'], advisory=True))

    def normalize(self, tid, items):
        if not isinstance(items, list) or len(items) > 64:
            raise ContractError('items.must_be_bounded_array')
        t = self.rt.task(tid)
        root = self.rt.data('hosts', t['host_key']).get('workspace_dir')
        if not root:
            raise ContractError('scope.workspace_required')
        result, ids = [], set()
        fields = {'criterion_id','text','kind','scope','check','reason','example','origin','evidence_refs','uncertainty'}
        for raw in items:
            if not isinstance(raw, dict) or set(raw) - fields:
                raise ContractError('items.unknown_fields')
            item = copy.deepcopy(raw)
            for k in ('text','kind'):
                if not isinstance(item.get(k), str) or not 1 <= len(item[k]) <= 2000:
                    raise ContractError('items.' + k + '.required')
            if item['kind'] not in ('deterministic_gate','evidence_check','advisory'):
                raise ContractError('items.kind.invalid')
            for k in ('reason','example','uncertainty'):
                if not isinstance(item.get(k, ''), str) or len(item.get(k, '')) > 2000:
                    raise ContractError('items.' + k + '.invalid')
            origin = item.setdefault('origin', 'user_refinement')
            if origin not in ('user_original','user_refinement','assistant_suggestion'):
                raise ContractError('items.origin.invalid')
            refs = item.setdefault('evidence_refs', [])
            if not isinstance(refs, list) or len(refs) > 32 or any(not isinstance(x,str) or len(x)>256 for x in refs):
                raise ContractError('items.evidence_refs.invalid')
            scope = item.setdefault('scope', [])
            if not isinstance(scope, list) or len(scope) > 32:
                raise ContractError('items.scope.invalid')
            item['scope'] = sorted(set(safe_path(root, x, item['kind']=='deterministic_gate') for x in scope))
            check = item.setdefault('check', {})
            if not isinstance(check, dict):
                raise ContractError('items.check.invalid')
            if item['kind'] == 'deterministic_gate':
                if check != {'kind':'protected_paths'} or not item['scope']:
                    raise ContractError('items.unsupported_gate')
                support = 'synchronous_gate'
            elif item['kind'] == 'evidence_check':
                if check == {'recipe_id':'unittest_summary_v1'} and item['scope']:
                    support = 'receipt_required'
                else:
                    support = 'requires_manual_verification'
            else:
                support = 'advisory_only'
            ident = item.setdefault('criterion_id', 'crit-' + uuid.uuid4().hex[:16])
            if not isinstance(ident,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',ident) or ident in ids:
                raise ContractError('items.criterion_id.invalid_or_duplicate')
            ids.add(ident)
            item['definition_hash'] = digest({k:item[k] for k in ('text','kind','scope','check')})
            item['enforcement_support'] = support
            result.append(item)
        return result

    def mutate(self, tid, action, body):
        rt = self.rt
        allowed = {'request_id','run_id','epoch','binding_revision','recorded_only','expected_contract_version',
                   'objective','items','draft_id','expected_diff_hash','item_ids','accept_unconfirmed'}
        if not isinstance(body,dict) or set(body)-allowed:
            raise ContractError('contract.unknown_fields')
        request = body.get('request_id')
        if not isinstance(request,str) or not 1<=len(request)<=128:
            raise ContractError('request_id_required')
        intent = dict(task=tid,action=action,body=body)
        with rt.tx():
            prior = rt.replay('contracts:'+request, intent)
            if prior:
                _,_,run = rt.controls.active(tid)
                if body.get('run_id')!=run['run_id'] or body.get('epoch')!=run['epoch']:
                    raise ContractError('contract.stale_replayed_run',409)
                return prior
            t,h,r = rt.controls.fence(tid, body)
            c = self.current(tid)
            if type(body.get('expected_contract_version')) is not int or body['expected_contract_version'] != c['version']:
                raise ContractError('contract.version_conflict',409)
            w = rt.store.planning.get(tid)
            if action=='drafts':
                objective = body.get('objective', c['objective'])
                if not isinstance(objective,str) or not 1<=len(objective)<=8000:
                    raise ContractError('contract.objective.invalid')
                items = self.normalize(tid,body.get('items',[]))
                d = dict(draft_id='draft-'+uuid.uuid4().hex,task_id=tid,run_id=r['run_id'],epoch=r['epoch'],
                         base_version=c['version'],plan_revision=w['revision'],objective=objective,items=items,status='draft',schema_revision=1)
                d['diff_hash'] = digest(dict(base_version=c['version'],objective=objective,items=items))
                rt.db.execute('INSERT INTO contract_drafts VALUES (?,?,?)',(d['draft_id'],tid,wire(d)))
                result = dict(draft=d)
            elif action in ('confirm','revoke'):
                if action=='confirm':
                    row=rt.db.execute('SELECT data FROM contract_drafts WHERE id=? AND task=?',(body.get('draft_id'),tid)).fetchone()
                    if not row:raise ContractError('contract.draft_unknown')
                    d=json.loads(row['data'])
                    if (d['base_version'],d['run_id'],d['epoch'],d['plan_revision']) != (c['version'],r['run_id'],r['epoch'],w['revision']):
                        raise ContractError('contract.draft_stale',409)
                    if body.get('expected_diff_hash')!=d['diff_hash']:raise ContractError('contract.diff_conflict',409)
                    objective, items = d['objective'], d['items']
                else:
                    ids=body.get('item_ids')
                    if not isinstance(ids,list) or not ids or any(x not in [i['criterion_id'] for i in c['items']] for x in ids):
                        raise ContractError('contract.revoke_items_invalid')
                    objective,items=c['objective'],[x for x in c['items'] if x['criterion_id'] not in ids]
                result=self.commit(t,h,r,c,objective,items,body)
                if action=='confirm':
                    d.update(status='confirmed',confirmed_version=result['contract']['version'])
                    rt.db.execute('UPDATE contract_drafts SET data=? WHERE id=?',(wire(d),d['draft_id']))
            else:
                raise ContractError('contract.action_invalid')
            rt.remember('contracts:'+request,intent,result)
            return result

    def commit(self,t,h,r,old,objective,items,body,legacy=False):
        rt=self.rt;tid=t['task_id']
        paths=sorted(set(p for item in items if item['kind']=='deterministic_gate' for p in item['scope']))
        old_paths=t.get('control_contract',{}).get('protected_paths',[])
        gate_changed=paths!=old_paths or objective!=t['objective']
        if gate_changed:
            state=rt.controls.state(tid)
            if r.get('gate')!='gate_blocked':raise ContractError('contract.pause_before_gate_change',409)
            if state['inflight_count']:raise ContractError('contract.inflight_tools_still_active',409)
            if state['unconfirmed_inflight'] and body.get('accept_unconfirmed') is not True:
                raise ContractError('contract.unconfirmed_requires_review',409)
        version=old['version']+1
        c=dict(schema_revision=1,task_id=tid,version=version,gate_revision=gate_version(t)+int(gate_changed),
               status='legacy_import' if legacy else 'confirmed',original_objective=t.get('original_objective',t['objective']),
               objective=objective,items=items,protected_paths=paths,run_id=r['run_id'],epoch=r['epoch'],
               change_kind='gate' if gate_changed else 'review',previous_version=old['version'])
        c['content_hash']=digest(c)
        rt.db.execute('INSERT INTO contract_versions VALUES (?,?,?)',(tid,version,wire(c)))
        for item in items:
            rt.db.execute('INSERT INTO contract_items VALUES (?,?,?,?)',(tid,version,item['criterion_id'],wire(item)))
        t.update(original_objective=c['original_objective'],objective=objective,
                 control_contract=dict(version=version,gate_revision=c['gate_revision'],protected_paths=paths))
        if gate_changed:
            rt.cancel_deliveries(tid)
            w=rt.store.planning.get(tid)
            meta=rt.store.get_session(tid)
            if w.get('pending_card'):
                from store import atomic_write_json
                cid=w['pending_card'];card=rt.store.get_card(tid,cid)
                card['decision']=dict(status='decided',action='revise_review',guidance='合同门禁改变，须重提计划',requires_explicit_continue=True)
                atomic_write_json(rt.store._cards_dir(tid)/(cid+'.json'),card)
                waiter=rt.store._waiters.get((tid,cid))
                if waiter:waiter.set()
            w.update(phase='revising',pending_card=None,review_after_revision=True,needs_plan_review=True,active_step_ids=[])
            meta['workflow']=w;meta['breakpoint'].update(active_checkpoint_id=None,status='must_checkpoint',manual_pause_requested=True)
            rt.store._save_meta_locked(meta)
        rt.put('tasks',tid,t)
        h['binding_revision']+=1;rt.put('hosts',h['host_key'],h);rt.notify(h)
        return dict(contract=c,requires_plan_review=gate_changed,control=rt.controls.state(tid))

    def legacy_paths(self,t,h,r,paths):
        old=self.current(t['task_id'])
        items=[x for x in old['items'] if x['kind']!='deterministic_gate']
        if paths:
            items+=self.normalize(t['task_id'],[dict(criterion_id='legacy-protected-paths',kind='deterministic_gate',text='受保护路径',scope=paths,check={'kind':'protected_paths'})])
        result=self.commit(t,h,r,old,t['objective'],items,{},legacy=True)
        # Preserve the old explicit path-editor invalidation, not review-only changes.
        self.rt.cancel_deliveries(t['task_id'])
        return result
