"""Fenced task controls, independent of the asynchronous intent-tree observer."""
import hashlib
import json
import os
import time
from contracts import gate_version


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


class TaskControls:
    def __init__(self,runtime):self.rt=runtime

    def active(self,tid):
        rt=self.rt;t=rt.task(tid);h=rt.data('hosts',t['host_key'])
        if h['active_task_id']!=tid or not h['active_run_id']:raise ValueError('control_target_not_active')
        r=rt.data('runs',h['active_run_id'])
        if r['state']!='active':raise ValueError('control_run_not_active')
        return t,h,r

    def state(self,tid):
        rt=self.rt
        with rt.tx():
            t,h,r=self.active(tid);rows=rt.db.execute('SELECT data FROM calls WHERE run=?',(r['run_id'],)).fetchall()
            calls=[json.loads(x['data']) for x in rows]
            delivery=rt.latest_delivery(tid)
            provider=getattr(rt,'receipt_provider',None)
            receipt=provider(t,h,r,delivery) if provider else dict(consumed=False,replied='unconfirmed',tree_updated='unconfirmed',reply_source_seq=None)
            return dict(task_id=tid,run_id=r['run_id'],epoch=r['epoch'],binding_revision=h['binding_revision'],
                gate=r.get('gate','running'),contract=t.get('control_contract',dict(version=0,protected_paths=[])),
                inflight_count=sum(not x['done'] and not x.get('control') and not x.get('unconfirmed_inflight') for x in calls),
                unconfirmed_inflight=sum(bool(x.get('unconfirmed_inflight')) and not x['done'] for x in calls),
                workspace_capture=r.get('pause_workspace'),replied='requires_correlated_native_events',tree_updated='requires_same_source_reply_seq',
                pause_contract_version=r.get('pause_contract_version'),
                delivery_receipt=dict(queued=bool(delivery),delivered=bool(delivery and delivery['status']=='delivered'),**receipt),
                latest_delivery=delivery,authority='live_task_not_display_snapshot')

    def fence(self,tid,body):
        t,h,r=self.active(tid)
        if body.get('recorded_only') is True:raise ValueError('recorded_reader_cannot_control')
        for name,want in (('run_id',r['run_id']),('epoch',r['epoch']),('binding_revision',h['binding_revision'])):
            if type(body.get(name)) is not type(want) or body[name]!=want:raise ValueError('stale_or_missing_'+name)
        if not isinstance(body.get('request_id'),str) or not 1<=len(body['request_id'])<=128:raise ValueError('request_id_required')
        return t,h,r

    def workspace(self,h):
        snap=self.rt.store.capture_workspace_snapshot(h.get('workspace_dir'))
        q=snap.get('quality',{})
        return dict(digest=digest(snap.get('files',{})),scope=q.get('declared_scope'),
                    reliable=q.get('capture_consistency')=='matched_two_passes' and q.get('declared_scope_complete') is True,
                    captured_at=time.time(),is_restore_point=False)

    def apply(self,tid,body):
        rt=self.rt
        if not isinstance(body,dict):raise ValueError('control_body_required')
        allowed={'action','request_id','run_id','epoch','binding_revision','recorded_only','text','contract','preview_hash','review_workspace_digest','delivery_id','resolution','accept_unconfirmed','review_contract_version'}
        if set(body)-allowed:raise ValueError('unknown_control_fields')
        intent=dict(task=tid,body=body)
        with rt.tx():
            # A successful retry returns its original result even after revision advanced.
            request=body.get('request_id')
            if not isinstance(request,str) or not request:raise ValueError('request_id_required')
            replay=rt.replay('control:'+request,intent)
            if replay:
                _,_,current=self.active(tid)
                if body.get('run_id')!=current['run_id'] or body.get('epoch')!=current['epoch']:raise ValueError('stale_replayed_run')
                return replay
            t,h,r=self.fence(tid,body);action=body.get('action');result={}
            if action=='pause':
                r['gate']='gate_blocked';r['pause_workspace']=self.workspace(h)
                r['pause_contract_version']=gate_version(t)
                rt.store.request_manual_pause(tid)
            elif action=='workspace_review':
                result=dict(workspace_review=self.workspace(h))
            elif action=='preflight':
                text=body.get('text','')
                if not isinstance(text,str) or not text.strip() or len(text)>8000:raise ValueError('guidance_text_required')
                contract=t.get('control_contract',dict(version=0,protected_paths=[]))
                # Do not pretend to infer natural-language effects deterministically.
                result=dict(preview_hash=digest(dict(run=r['run_id'],epoch=r['epoch'],revision=h['binding_revision'],contract=contract,text=text)),
                    contract_version=contract['version'],text=text,model_calls=0,
                    findings=[dict(kind='protected_object_mentioned',path=p) for p in contract.get('protected_paths',[]) if p.casefold() in text.casefold()],
                    limitations=['natural_language_effects_not_proven','ruled_out_and_unverified_changes_require_bound_semantic_source'],
                    sends_guidance=False)
            elif action=='contract':
                c=body.get('contract')
                if not isinstance(c,dict) or set(c)!={'protected_paths'} or not isinstance(c['protected_paths'],list) or len(c['protected_paths'])>64:raise ValueError('invalid_control_contract')
                paths=[]
                for path in c['protected_paths']:
                    if not isinstance(path,str) or not os.path.isabs(path):raise ValueError('absolute_protected_path_required')
                    paths.append(os.path.normcase(os.path.realpath(path)))
                result=rt.contracts.legacy_paths(t,h,r,sorted(set(paths)))
                rt.remember('control:'+request,intent,result)
                return result
            elif action in ('continue','guide'):
                if r.get('gate')!='gate_blocked':raise ValueError('pause_gate_before_continue_or_guidance')
                state=self.state(tid)
                if state['inflight_count']:raise ValueError('inflight_tools_still_active')
                if state['unconfirmed_inflight'] and body.get('accept_unconfirmed') is not True:raise ValueError('unconfirmed_results_require_explicit_review')
                version=gate_version(t)
                if version!=r.get('pause_contract_version',0) and body.get('review_contract_version')!=version:raise ValueError('contract_drift_requires_review')
                if rt.store.planning.get(tid).get('needs_plan_review'):raise ValueError('contract_changed_requires_new_plan_approval')
                current=self.workspace(h);prior=r.get('pause_workspace') or {}
                if not current['reliable']:raise ValueError('workspace_capture_unavailable_requires_review')
                if current['digest']!=prior.get('digest') and body.get('review_workspace_digest')!=current['digest']:
                    raise ValueError('workspace_drift_recheck_control_state')
                if action=='guide':
                    text=body.get('text','')
                    if not isinstance(text,str) or not text.strip() or len(text)>8000:raise ValueError('guidance_text_required')
                    c=t.get('control_contract',dict(version=0,protected_paths=[]))
                    expected=digest(dict(run=r['run_id'],epoch=r['epoch'],revision=h['binding_revision'],contract=c,text=text))
                    if body.get('preview_hash')!=expected:raise ValueError('guidance_preview_stale')
                    rt.cancel_deliveries(tid)
                    result['delivery']=rt.queue_delivery(h,t,text,request_id='control-guide:'+request)
                # No blocked tool arguments are cached or replayed.
                meta=rt.store.get_session(tid)
                if meta['breakpoint'].get('active_checkpoint_id'):raise ValueError('checkpoint_requires_workflow_decision')
                meta['breakpoint'].update(status='running',manual_pause_requested=False,pause_reason=None)
                rt.store._save_meta_locked(meta);r['gate']='running'
            elif action=='resolve_uncertain':
                d=rt.data('deliveries',body.get('delivery_id',''))
                if d['task_id']!=tid or d['run_id']!=r['run_id'] or d['status']!='uncertain':raise ValueError('uncertain_delivery_target_required')
                if body.get('resolution')=='confirmed_delivered':d.update(status='delivered',operator_confirmed=True)
                elif body.get('resolution')=='resend_explicitly':
                    d.update(status='cancelled',operator_confirmed=True)
                    result['delivery']=rt.queue_delivery(h,t,d['text'],request_id='control-resend:'+request)
                else:raise ValueError('uncertain_resolution_required')
                rt.put('deliveries',d['delivery_id'],d)
            else:raise ValueError('unknown_control_action')
            if action not in ('preflight','workspace_review'):
                rt.put('runs',r['run_id'],r);h['binding_revision']+=1
                rt.put('hosts',h['host_key'],h);rt.notify(h)
            result.update(control=self.state(tid))
            rt.remember('control:'+request,intent,result)
            return result

    def boundary(self,t,h,name,args):
        paths=t.get('control_contract',{}).get('protected_paths',[])
        if not paths:return None
        bare=name.replace('\\','/').split('/')[-1].lower()
        # Arbitrary shell/script effects cannot be inferred as safe by parsing text.
        if bare in ('pwsh','bash','shell','exec','execute','python','node','powershell'):
            return 'protected_paths_require_structured_write_tools_shell_effects_unknown'
        if bare in ('read','read_file','glob','grep','list','ls','working_directory'):return None
        if bare not in ('edit','write','write_file','edit_file','apply_patch','delete','move','rename'):
            return 'protected_paths_unknown_tool_effects'
        if not isinstance(args,dict):return 'write_target_unknown'
        targets=[args[k] for k in ('path','file_path','filename','target','destination','source') if isinstance(args.get(k),str)]
        if not targets:return 'write_target_unknown'
        for target in targets:
            actual=os.path.normcase(os.path.realpath(os.path.join(h.get('workspace_dir') or '',target)))
            for protected in paths:
                try:
                    if os.path.commonpath([actual,protected])==protected:return 'protected_path_write_blocked'
                except ValueError:pass
        return None
