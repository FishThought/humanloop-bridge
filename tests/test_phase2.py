import json
from pathlib import Path
import shutil
import subprocess
import unittest
import test_task_runtime as fixtures
from server import BridgeServer


class Phase2Tests(fixtures.TaskRuntimeTests):
    # Reuse fixtures, not inherited first-stage test methods (filtered below).
    def test_draft_does_not_observe_or_reserve_host(self):
        d=self.rt.create(self.host,'draft','goal','draft-create',0,activate=False)
        self.assertEqual(self.rt.task(d['task_id'])['lifecycle'],'draft')
        self.assertEqual(self.rt.binding(self.host)['mode'],'inactive')
        self.assertTrue(self.pre()['allow'])
        self.assertIsNone(self.rt.latest_delivery(d['task_id']))
        other=self.create('other')
        self.assertEqual(self.rt.binding(self.host)['host']['active_task_id'],other)

    def test_launch_waits_for_idle_rules_and_claims_once(self):
        d=self.rt.create(self.host,'launch','target text','launch-create',0,launch=True)
        tid=d['task_id'];self.ack(True)
        self.assertIsNone(self.rt.delivery(self.host,'runtime-test')['delivery'])
        self.ack();self.ack()
        msg=self.rt.delivery(self.host,'runtime-test')['delivery']
        self.assertEqual(msg['text'],'target text')
        self.assertIsNone(self.rt.delivery(self.host,'runtime-test')['delivery'])
        self.rt.delivery(self.host,'runtime-test',msg['delivery_id'],'delivered')
        self.rt.delivery(self.host,'runtime-test',msg['delivery_id'],'delivered')
        self.assertEqual(self.store.get_session(tid)['task']['delivery']['status'],'delivered')

    def test_draft_start_and_resume_each_queue_one_target(self):
        d=self.rt.create(self.host,'draft','target','create-draft',0,activate=False)
        tid=d['task_id'];h=self.rt.binding(self.host)['host']
        args=(tid,'start','start-once',h['binding_revision'],None)
        a=self.rt.action(*args);self.assertEqual(a,self.rt.action(*args))
        self.assertEqual(len(self.rt.task(tid)['run_ids']),1)
        self.ack();self.ack();msg=self.rt.delivery(self.host,'runtime-test')['delivery']
        self.rt.delivery(self.host,'runtime-test',msg['delivery_id'],'delivered')
        self.action(tid,'suspend');self.ack();self.action(tid,'resume');self.ack();self.ack()
        m2=self.rt.delivery(self.host,'runtime-test')['delivery']
        self.assertNotEqual(m2['run_id'],msg['run_id'])
        self.assertIn('继续',m2['text'])

    def test_stop_cancels_queued_and_uncertain_never_replays(self):
        d=self.rt.create(self.host,'launch','target','create-launch',0,launch=True)
        self.action(d['task_id'],'stop')
        self.assertEqual(self.rt.latest_delivery(d['task_id'])['status'],'cancelled')
        d=self.rt.create(self.host,'next','target2','create-next',self.rt.binding(self.host)['host']['binding_revision'],launch=True)
        self.ack();self.ack();m=self.rt.delivery(self.host,'runtime-test')['delivery']
        self.rt.delivery(self.host,'runtime-test',m['delivery_id'],'uncertain','transport failed after native inbox write')
        self.assertIsNone(self.rt.delivery(self.host,'runtime-test')['delivery'])
        with self.assertRaises(ValueError):self.rt.delivery(self.host,'wrong-runtime',m['delivery_id'],'delivered')

    def test_native_followup_and_slash_command_share_outbox(self):
        if not shutil.which('node'):self.skipTest('node missing')
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.store.data_dir,auth_enabled=False);server.start_background()
        entry=(Path(__file__).resolve().parent.parent/'lib/host-runtime.js').as_uri()
        script=r'''import {createHostRuntime} from ENTRY;
const hooks={},effects=[],messages=[];let command,sections=0;
const agent={status:'idle',session:{id:'chat-A',cwd:WORKSPACE},
 ctx:{systemPrompt:{section(){sections++;return()=>sections--},context(){return()=>{}}}},
 followup(m){if(sections!==1)throw Error('prompt not installed before wake');if(m.role!=='user'||!m.id)throw Error('invalid native message');messages.push(m)}};
const ctx={on(k,v){hooks[k]=v},effect(f){effects.push(f)},inject(deps,fn){if(deps.includes('commands'))fn({commands:{register(c){command=c}}})}};
createHostRuntime(ctx,{host:'127.0.0.1',port:PORT,token:()=>null});
await hooks['agent/created']({agent});
const base='http://127.0.0.1:PORT';
const post=async(p,b)=>{const r=await fetch(base+p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});if(!r.ok)throw Error(await r.text());return r.json()};
const hs=await(await fetch(base+'/api/hosts')).json(),h=hs.hosts.find(h=>h.external_session_id==='chat-A');
const draft=await post('/api/tasks',{host_key:h.host_key,title:'UI draft',objective:'web target',request_id:'ui-draft',expected_binding_revision:h.binding_revision,activate:false});
await hooks['agent/pre-step']({agent},async()=>{});if(messages.length)throw Error('draft woke Agent');
await post(`/api/tasks/${draft.task_id}/actions`,{action:'start',request_id:'ui-start',expected_binding_revision:h.binding_revision,expected_epoch:h.activation_epoch,expected_run_id:null});
for(let i=0;i<20&&!messages.length;i++){await hooks['agent/pre-step']({agent},async()=>{});await new Promise(r=>setTimeout(r,20))}
if(messages.length!==1||messages[0].content[0].text!=='web target')throw Error('web followup missing');
await hooks['agent/pre-step']({agent},async()=>{});if(messages.length!==1)throw Error('duplicate delivery');
let r=await command.handler({agent,rawInput:'stop',commandId:'stop1'});if(r.kind!=='success')throw Error(r.text);
await hooks['agent/pre-step']({agent},async()=>{});
r=await command.handler({agent,rawInput:'start slash target',commandId:'start1'});if(r.kind!=='success')throw Error(r.text);
for(let i=0;i<20&&messages.length<2;i++){await hooks['agent/pre-step']({agent},async()=>{});await new Promise(r=>setTimeout(r,20))}
if(messages.length!==2||messages[1].content[0].text!=='slash target')throw Error('slash wake missing');
const status=await command.handler({agent,rawInput:'status'});if(!status.text.includes('http://'))throw Error('status link missing');
for(const f of effects){const d=f();if(typeof d==='function')d()}
console.log('WEB_DRAFT_START_NATIVE_FOLLOWUP_ONCE_AND_SLASH_PASS');'''.replace('ENTRY',json.dumps(entry)).replace('WORKSPACE',json.dumps(str(self.ws))).replace('PORT',str(server.port))
        try:
            result=subprocess.run(['node','--input-type=module','-e',script],capture_output=True,text=True,timeout=25)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('SLASH_PASS',result.stdout)
        finally:server.close()

    def test_pending_draft_start_cancel_releases_host_and_operation_tracks_delivery(self):
        d=self.rt.create(self.host,'draft-cancel','goal text','draft-c1',0,activate=False)
        tid=d['task_id'];h=self.rt.binding(self.host)['host']
        self.rt.action(tid,'start','start-c1',h['binding_revision'],None)
        op=self.rt.operation('start-c1')
        self.assertEqual(op['operation_state'],'pending')
        self.assertEqual(op['delivery']['status'],'queued')
        h2=self.rt.binding(self.host)['host']
        self.assertEqual(h2['pending_task_id'],tid)
        self.rt.action(tid,'stop','stop-c1',h2['binding_revision'],h2['active_run_id'])
        h3=self.rt.binding(self.host)['host']
        self.assertIsNone(h3['pending_task_id'])
        self.assertIsNone(h3['active_run_id'])
        self.assertEqual(self.rt.latest_delivery(tid)['status'],'cancelled')
        self.assertEqual(self.rt.task(tid)['lifecycle'],'stopped')
        # Host must be free to start a subsequent task without deadlock.
        d2=self.rt.create(self.host,'after-cancel','goal2','after-c1',h3['binding_revision'],activate=True,launch=True)
        self.assertEqual(self.rt.binding(self.host)['host']['pending_task_id'],d2['task_id'])

    def test_slash_multiline_attachments_status_busy_and_abort(self):
        if not shutil.which('node'):self.skipTest('node missing')
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.store.data_dir,auth_enabled=False);server.start_background()
        entry=(Path(__file__).resolve().parent.parent/'lib/host-runtime.js').as_uri()
        script=r'''import {createHostRuntime, parseHlCommand} from ENTRY;
const parsed=parseHlCommand('start 第一行 "带引号"\n  第二行 C:\\path\\a.py');
if(parsed.verb!=='start'||!parsed.value.includes('\n  第二行 C:\\path\\a.py'))throw Error('parse broken: '+JSON.stringify(parsed));
const hooks={},effects=[],messages=[];let command,cmdDisposed=0,sections=0;
const agent={status:'idle',session:{id:'chat-B',cwd:WORKSPACE},
 ctx:{systemPrompt:{section(){sections++;return()=>sections--},context(){return()=>{}}}},
 followup(m){if(sections!==1)throw Error('prompt missing');messages.push(m)}};
const ctx={on(k,v){hooks[k]=v},effect(f){effects.push(f)},inject(deps,fn){
 if(deps.includes('commands'))fn({commands:{register(c){command=c;return()=>cmdDisposed++}},effect(f){effects.push(f)}});
}};
createHostRuntime(ctx,{host:'127.0.0.1',port:PORT,uiUrl:'http://127.0.0.1:8777',token:()=>null});
await hooks['agent/created']({agent});
if(!command.input?.attachments)throw Error('attachments flag missing');
const badVerb=await command.handler({agent,rawInput:'unknowncmd hi',commandId:'bad1'});
if(badVerb.kind!=='error')throw Error('unknown verb must fail');
const badAtt=await command.handler({agent,rawInput:'create only draft',commandId:'att1',attachments:[{type:'image',data:'x'}]});
if(badAtt.kind!=='error')throw Error('non-start attachment must fail');
const ac=new AbortController();ac.abort();
const aborted=await command.handler({agent,rawInput:'start never',commandId:'ab1',signal:ac.signal});
if(aborted.kind!=='error')throw Error('aborted signal must fail');
const multiline='检查 "核心模块"\n  步骤A: D:\\repo\\main.py';
const att=[{type:'image',mimeType:'image/png',data:'AA=='},{type:'file',path:'README.md'}];
const r1=await command.handler({agent,rawInput:'start '+multiline,commandId:'s1',attachments:att});
if(r1.kind!=='success'||!r1.text.includes('已投递'))throw Error('start failed: '+r1.text);
if(messages.length!==1||messages[0].content.length!==3)throw Error('attachments order wrong');
if(messages[0].content[0].type!=='image'||messages[0].content[2].text!==multiline)throw Error('multiline lost');
const conflict=await command.handler({agent,rawInput:'start second',commandId:'s2'});
if(conflict.kind!=='error'||!conflict.text.includes('hl-'))throw Error('conflict message missing task id');
const mId=r1.text.match(/hl-[a-f0-9]+/)[0];
const susp=await command.handler({agent,rawInput:'suspend',commandId:'su1'});
if(susp.kind!=='success'||!susp.text.includes('自由聊天'))throw Error('suspend failed: '+susp.text);
const hist=await command.handler({agent,rawInput:'status '+mId,commandId:'st1'});
if(hist.kind!=='success'||!hist.text.includes(mId)||!hist.text.includes('已挂起'))throw Error('history status failed: '+hist.text);
if(sections!==0)throw Error('history status must not activate task');
agent.status='running';
const busyStart=await command.handler({agent,rawInput:'start busy task',commandId:'bs1'});
if(busyStart.kind!=='success'||!busyStart.text.includes('等待当前执行边界'))throw Error('busy start text wrong: '+busyStart.text);
if(sections!==0||messages.length!==1)throw Error('busy start interfered with old turn');
agent.status='idle';
await hooks['agent/status']({agent});
for(let i=0;i<25&&messages.length<2;i++){await new Promise(r=>setTimeout(r,30))}
if(messages.length!==2||messages[1].content[0].text!=='busy task')throw Error('busy transition failed');
for(const f of effects){const d=f();if(typeof d==='function')d()}
if(cmdDisposed!==1)throw Error('command not disposed on unload');
console.log('PHASE2_FULL_CONTRACT_PASS');'''.replace('ENTRY',json.dumps(entry)).replace('WORKSPACE',json.dumps(str(self.ws))).replace('PORT',str(server.port))
        try:
            result=subprocess.run(['node','--input-type=module','-e',script],capture_output=True,text=True,timeout=25)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('PHASE2_FULL_CONTRACT_PASS',result.stdout)
        finally:server.close()

    def test_delete_task_releases_active_host_and_keeps_host_record(self):
        import urllib.request
        d1=self.rt.create(self.host,'active-to-del','goal','del-1',0,activate=True,launch=True)
        tid1=d1['task_id']
        self.ack();self.ack()
        with self.assertRaises(ValueError):
            self.rt.delete_task(tid1, force=False)
        res=self.rt.delete_task(tid1, force=True)
        self.assertTrue(res['deleted'])
        self.assertTrue(res['released_host'])
        b=self.rt.binding(self.host)
        self.assertEqual(b['mode'],'inactive')
        self.assertIsNone(b['host']['active_task_id'])
        self.assertEqual(len(self.rt.list_tasks(self.host)),0)
        # Verify HTTP DELETE and POST /delete routes through BridgeServer
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.store.data_dir,auth_enabled=False);server.start_background()
        try:
            base=f'http://127.0.0.1:{server.port}'
            d2=self.rt.create(self.host,'http-del-post','goal2','del-2',b['host']['binding_revision'],activate=False)
            h=self.rt.binding(self.host)['host']
            req=urllib.request.Request(f"{base}/api/tasks/{d2['task_id']}/delete",data=json.dumps({'force':True,'request_id':'delete-http-once','expected_binding_revision':h['binding_revision'],'expected_epoch':h['activation_epoch'],'expected_run_id':h['active_run_id']}).encode(),headers={'Content-Type':'application/json'},method='POST')
            with urllib.request.urlopen(req,timeout=5) as r:
                self.assertTrue(json.loads(r.read())['deleted'])
            d3=self.rt.create(self.host,'http-del-verb','goal3','del-3',self.rt.binding(self.host)['host']['binding_revision'],activate=True)
            req2=urllib.request.Request(f"{base}/api/tasks/{d3['task_id']}?force=1",method='DELETE')
            with self.assertRaises(urllib.error.HTTPError) as caught:urllib.request.urlopen(req2,timeout=5)
            self.assertEqual(caught.exception.code,400)
            h=self.rt.binding(self.host)['host']
            req3=urllib.request.Request(f"{base}/api/tasks/{d3['task_id']}/delete",data=json.dumps({'force':True,'request_id':'delete-http-active','expected_binding_revision':h['binding_revision'],'expected_epoch':h['activation_epoch'],'expected_run_id':h['active_run_id']}).encode(),headers={'Content-Type':'application/json'},method='POST')
            with urllib.request.urlopen(req3,timeout=5) as r:self.assertTrue(json.loads(r.read())['released_host'])
            self.assertEqual(self.rt.binding(self.host)['mode'],'inactive')
        finally:server.close()

    def test_parked_wait_and_auto_wakeup_on_decision(self):
        import threading, urllib.request
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.store.data_dir,auth_enabled=False);server.start_background()
        try:
            base=server.base_url
            created=self.rt.create(self.host,'wakeup-demo','goal','wk-create',self.rt.binding(self.host)['host']['binding_revision'],activate=True)
            tid=created['task_id']
            self.ack(False);self.ack(False)
            b=self.rt.binding(self.host)
            plan=self.store.planning.plan(tid,[{'step_id':'S1','title':'Inspect','done_when':'done'}],0)
            cid=plan['checkpoint_id']
            # 1. Task wait timeout returns parked=True / auto_wakeup=True cleanly (no wait_limit loop)
            parked=self.store.wait_for_decision(tid,cid,wait_seconds=0.05,count_empty_wait=True)
            self.assertTrue(parked.get('parked'))
            self.assertTrue(parked.get('auto_wakeup'))
            self.assertIn('自动唤醒',parked['message'])
            # 2. Decision via HTTP when parked (no active waiter) queues an auto-wakeup delivery
            req=urllib.request.Request(
                f"{base}/api/sessions/{tid}/workflow/decide",
                data=json.dumps({
                    'run_id':b['host']['active_run_id'],'epoch':b['host']['activation_epoch'],
                    'checkpoint_id':cid,'plan_revision':1,'decision_id':'dec-wk-1','request_id':'dec-wk-1','expected_binding_revision':b['host']['binding_revision'],'action':'continue'
                }).encode('utf-8'),
                headers={'Content-Type':'application/json'},method='POST',
            )
            with urllib.request.urlopen(req,timeout=5) as r:
                dec_res=json.loads(r.read())
            self.assertIn('wakeup_delivery',dec_res)
            self.assertEqual(dec_res['wakeup_delivery']['status'],'queued')
            self.ack(False)
            claimed=self.rt.delivery(self.host,'runtime-test')['delivery']
            self.assertEqual(claimed['delivery_id'],dec_res['wakeup_delivery']['delivery_id'])
            self.assertIn('直接放行',claimed['text'])
            # 3. Decision while an active waiter IS blocking does NOT queue a duplicate wakeup delivery
            self.rt.delivery(self.host,'runtime-test',claimed['delivery_id'],'delivered')
            cid2=self.store.planning.checkpoint(tid,1,[{'step_id':'S1','status':'completed','summary':'done'}],title='done',problem='p',plan='p')
            waiter_out={}
            def run_wait():
                waiter_out['res']=server.app.store.wait_for_decision(tid,cid2,wait_seconds=5.0,tick_interval=0.05)
            th=threading.Thread(target=run_wait,daemon=True);th.start()
            import time
            deadline=time.monotonic()+2.0
            while not server.app.store.has_active_waiter(tid,cid2) and time.monotonic()<deadline:
                time.sleep(0.01)
            self.assertTrue(server.app.store.has_active_waiter(tid,cid2))
            req2=urllib.request.Request(
                f"{base}/api/sessions/{tid}/workflow/decide",
                data=json.dumps({
                    'run_id':b['host']['active_run_id'],'epoch':b['host']['activation_epoch'],
                    'checkpoint_id':cid2,'plan_revision':1,'decision_id':'dec-wk-2','request_id':'dec-wk-2','expected_binding_revision':self.rt.binding(self.host)['host']['binding_revision'],'action':'continue'
                }).encode('utf-8'),
                headers={'Content-Type':'application/json'},method='POST',
            )
            with urllib.request.urlopen(req2,timeout=5) as r:
                dec_res2=json.loads(r.read())
            th.join(timeout=3)
            self.assertNotIn('wakeup_delivery',dec_res2)
            self.assertEqual(waiter_out['res']['status'],'decided')
            self.assertIsNone(self.rt.delivery(self.host,'runtime-test')['delivery'])
        finally:server.close()

    def test_stop_action_enforces_fixed_stop_reply(self):
        created=self.rt.create(self.host,'stop-demo','goal','st-create',self.rt.binding(self.host)['host']['binding_revision'],activate=True)
        tid=created['task_id']
        self.ack(False)
        b=self.rt.binding(self.host)
        plan=self.store.planning.plan(tid,[{'step_id':'S1','title':'Inspect','done_when':'done'}],0)
        cid=plan['checkpoint_id']
        self.rt.action(tid,'stop','st-stop',b['host']['binding_revision'],b['host']['active_run_id'])
        woken=self.store.wait_for_decision(tid,cid,wait_seconds=0.05)
        self.assertEqual(woken['action'],'task_stop')
        self.assertEqual(woken['fixed_reply'],'观测任务已停止')
        self.assertTrue(woken['conclude_turn'])
        self.assertIn('观测任务已停止',woken['guidance'])
        ext_id=b['host']['external_session_id']
        pre=self.rt.pre({'external_session_id':ext_id,'workspace_dir':str(self.ws),'call_id':'c-stop-1','tool_name':'read','tool_input':{}})
        self.assertFalse(pre['allow'])
        self.assertIn('观测任务已停止',pre['reason'])

    def test_fast_restart_new_runtime_takes_over_without_30s_lock(self):
        from store import BridgeStore
        # Simulate prior dsh process owning the host < 30s ago, then a fresh BridgeServer / TaskRuntime restart
        self.ack(False)
        restarted_rt=BridgeStore(self.store.data_dir).tasks
        h=restarted_rt.binding(self.host)['host']
        res=restarted_rt.acknowledge(self.host,h['binding_revision'],False,'runtime-after-restart')
        self.assertEqual(res['host']['runtime_id'],'runtime-after-restart')

# Inherited regression methods already execute once in test_task_runtime.py.
for name in list(vars(fixtures.TaskRuntimeTests)):
    if name.startswith('test_') and name not in vars(Phase2Tests):setattr(Phase2Tests,name,None)

