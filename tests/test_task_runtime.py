import concurrent.futures
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import urllib.request

from brancher import create_branch
from server import BridgeServer
from store import BridgeStore


class TaskRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.ws=Path(self.tmp.name)/'ws';self.ws.mkdir();(self.ws/'main.txt').write_text('one')
        self.store=BridgeStore(Path(self.tmp.name)/'rt');self.rt=self.store.tasks
        self.host=self.rt.register('chat-A',workspace_dir=str(self.ws))['host_key']
        self.n=0

    def tearDown(self):self.tmp.cleanup()

    def ack(self,busy=False):
        h=self.rt.binding(self.host)['host']
        return self.rt.acknowledge(self.host,h['binding_revision'],busy,'runtime-test')

    def create(self,name='first'):
        self.n+=1;h=self.rt.binding(self.host)['host']
        r=self.rt.create(self.host,name,name,'create-'+str(self.n),h['binding_revision'])
        self.ack();return r['task_id']

    def action(self,tid,action):
        self.n+=1;h=self.rt.binding(self.host)['host']
        return self.rt.action(tid,action,'action-'+str(self.n),h['binding_revision'],h['active_run_id'])

    def plan(self,tid):
        r=self.store.planning.plan(tid,[dict(step_id='S1',title='work',done_when='done')],0)
        self.store.planning.decide(tid,r['checkpoint_id'],1,'continue','approve')
        return r

    def pre(self,call='native-call',name='pwsh'):
        return self.rt.pre(dict(external_session_id='chat-A',workspace_dir=str(self.ws),call_id=call,dsh_call_id=call,tool_name=name,tool_input={'command':'echo hello'}))

    def test_free_chat_and_host_attach_create_no_tasks(self):
        self.assertTrue(self.pre()['allow']);self.assertEqual(self.rt.list_tasks(),[])
        self.assertEqual(self.store.list_sessions(),[])
        self.assertFalse(self.rt.post(dict(host_key=self.host,call_id='native-call',tool_response={}))['recorded'])

    def test_create_idempotence_and_parallel_exclusion(self):
        args=(self.host,'same','same','once',0)
        a=self.rt.create(*args);self.assertEqual(a,self.rt.create(*args))
        self.assertEqual(len(self.rt.list_tasks()),1)
        with self.assertRaises(ValueError):self.rt.create(self.host,'other','other','other',0)
        self.ack();self.assertEqual(self.rt.binding(self.host)['mode'],'active')

    def test_parallel_start_has_one_winner(self):
        def start(i):
            try:self.rt.create(self.host,'x','x',str(i),0);return True
            except ValueError:return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(start,range(10))),1)

    def test_suspend_resume_keeps_task_and_rechecks_changed_baseline(self):
        tid=self.create();self.plan(tid)
        rid=self.rt.binding(self.host)['host']['active_run_id']
        self.action(tid,'suspend');self.assertEqual(self.rt.binding(self.host)['mode'],'closing')
        self.ack(busy=True);self.assertEqual(self.rt.binding(self.host)['mode'],'closing')
        self.ack();self.assertEqual(self.rt.task(tid)['lifecycle'],'suspended')
        self.assertTrue(self.pre('chat-call')['allow'])
        (self.ws/'main.txt').write_text('changed')
        self.action(tid,'resume');self.ack()
        state=self.rt.binding(self.host)
        self.assertNotEqual(state['host']['active_run_id'],rid)
        self.assertTrue(state['task']['baseline_changed'])
        self.assertEqual(state['workflow']['phase'],'revising')
        self.assertEqual(len(self.rt.export(tid)['runs']),2)

    def test_late_result_and_duplicate_do_not_touch_second_task(self):
        first=self.create();self.plan(first);p=self.pre('slow-call')
        self.assertTrue(p['allow']);self.action(first,'finish');self.ack()
        second=self.create('second')
        before=self.store.get_session(second)['breakpoint'].copy()
        response=self.rt.post(dict(host_key=self.host,call_id='slow-call',tool_response={'exit_code':7}))
        self.assertEqual(response['task_id'],first)
        self.assertEqual(self.store.get_session(second)['breakpoint'],before)
        self.assertTrue(self.rt.post(dict(host_key=self.host,call_id='slow-call'))['duplicate'])
        self.assertEqual(len(self.rt.export(first)['calls']),1)
        self.assertEqual(self.store.read_events(first)[-1]['type'],'late_tool_result')

    def test_sql_workflow_is_authoritative_and_survives_restart(self):
        tid=self.create();self.plan(tid)
        raw=json.loads(self.store._meta_path(tid).read_text())
        self.assertNotIn('workflow',raw)
        again=BridgeStore(self.store.data_dir)
        self.assertEqual(again.planning.get(tid)['revision'],1)
        self.assertEqual(again.tasks.binding(self.host)['task']['task_id'],tid)

    def test_stale_requests_and_old_tasks_cannot_control_new_task(self):
        tid=self.create();r=self.plan(tid);old=self.rt.binding(self.host)['host'].copy()
        self.action(tid,'stop');self.ack();second=self.create('second')
        with self.assertRaises(ValueError):self.rt.action(tid,'stop','old',old['binding_revision'],old['active_run_id'])
        with self.assertRaises(ValueError):self.store.planning.plan(tid,[],1)
        with self.assertRaises(ValueError):self.rt.assert_control(second,'old-run',1,True)
        self.assertEqual(self.rt.binding(self.host)['task']['task_id'],second)

    def test_suspend_resolves_pending_waiter_without_continue(self):
        tid=self.create();r=self.store.planning.plan(tid,[dict(step_id='S1',title='x',done_when='x')],0)
        self.action(tid,'suspend')
        d=self.store.wait_for_decision(tid,r['checkpoint_id'],wait_seconds=0)
        self.assertNotEqual(d.get('action'),'continue')
        self.ack();self.assertEqual(self.rt.binding(self.host)['mode'],'inactive')

    def test_history_branch_inherits_frozen_plan_but_no_binding(self):
        tid=self.create();r=self.plan(tid)
        child=create_branch(self.store,tid,r['checkpoint_id'])
        t=self.rt.task(child['session_id'])
        self.assertEqual(t['origin_task_id'],tid)
        self.assertEqual(t['lifecycle'],'draft')
        self.assertEqual(self.rt.binding(self.host)['task']['task_id'],tid)
        self.assertEqual(self.store.planning.get(child['session_id'])['revision'],1)
        branch_host=self.rt.register('branch-chat',workspace_dir=child['workspace_dir'])
        self.rt.bind_branch(child['session_id'],branch_host['host_key'],'bind-branch',0)
        self.assertEqual(self.rt.task(child['session_id'])['host_key'],branch_host['host_key'])

    def test_pending_task_can_be_cancelled_without_live_host(self):
        result=self.rt.create(self.host,'pending','pending','pending',0)
        self.action(result['task_id'],'stop')
        self.assertEqual(self.rt.binding(self.host)['mode'],'inactive')
        self.assertEqual(self.rt.operation('pending')['operation_state'],'applied')

    def test_pending_activation_does_not_interfere_with_old_busy_turn(self):
        result=self.rt.create(self.host,'pending','pending','pending',0)
        self.ack(busy=True)
        pre=self.pre('old-turn-call')
        self.assertTrue(pre['allow'])
        self.assertIsNone(pre['workflow'])
        self.assertEqual(self.rt.export(result['task_id'])['calls'],[])
        self.ack()
        self.assertFalse(self.pre('new-task-call')['allow'])

    def test_missing_task_context_cannot_create_legacy_alias(self):
        tid=self.create()
        result=self.rt.pre(dict(external_session_id='chat-A',call_id='plan-call',tool_name='mcp__humanloop__hl_plan',tool_input={'steps':[]}))
        self.assertFalse(result['allow'])
        self.assertIn(tid,result['reason'])

    def test_legacy_migration_is_explicit_and_never_activates(self):
        meta=self.store.create_session(workspace_dir=str(self.ws),external_session_id='old-chat')
        self.store.planning.configure(meta['session_id'])
        report=self.rt.migration_report();self.assertTrue(report['dry_run'])
        self.assertEqual(self.rt.list_tasks(),[])
        result=self.rt.migrate([meta['session_id']],'migration')
        self.assertFalse(result['activated'])
        task=self.rt.task(meta['session_id'])
        self.assertEqual(task['lifecycle'],'suspended')
        self.assertIsNone(self.rt.binding(task['host_key'])['host']['active_task_id'])

    def test_task_parallel_budget_is_reserved_in_sql_transaction(self):
        tid=self.create();self.plan(tid)
        self.store.update_mode(tid,mode='auto_step',max_ops_without_card=2)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda i:self.pre('call-'+str(i)),range(10)))
        self.assertEqual(sum(x['allow'] for x in results),2)
        self.assertEqual(self.store.planning.get(tid)['phase'],'checkpoint_required')

    def test_http_mcp_requires_run_fence_and_sse_publishes_binding(self):
        import urllib.error
        tid=self.create()
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.store.data_dir,auth_enabled=False);server.start_background()
        def post(path,body,headers=None):
            request=urllib.request.Request(server.base_url+path,data=json.dumps(body).encode(),headers={'Content-Type':'application/json',**(headers or {})})
            with urllib.request.urlopen(request,timeout=5) as response:return dict(response.headers),json.load(response)
        try:
            headers,_=post('/mcp',dict(jsonrpc='2.0',id=1,method='initialize',params={}))
            h={'Mcp-Session-Id':headers['Mcp-Session-Id']}
            def call(name,args):return post('/mcp',dict(jsonrpc='2.0',id=2,method='tools/call',params=dict(name=name,arguments=args)),h)[1]['result']
            call('hl_attach',dict(session_id=tid,workspace_dir=str(self.ws)))
            args=dict(base_revision=0,steps=[dict(step_id='S1',title='x',done_when='x')])
            self.assertTrue(call('hl_plan',args).get('isError'))
            b=self.rt.binding(self.host)
            args.update(session_id=tid,run_id=b['host']['active_run_id'],epoch=b['host']['activation_epoch'])
            self.assertFalse(call('hl_plan',args).get('isError'))
            with urllib.request.urlopen(server.base_url+'/api/hosts/'+self.host+'/events',timeout=5) as stream:
                self.assertIn('text/event-stream',stream.headers['Content-Type'])
                stream.readline();line=stream.readline().decode()
                self.assertTrue(line.startswith('data:'))
                self.assertEqual(json.loads(line[5:])['task']['task_id'],tid)
        finally:server.close()

    def test_native_runtime_applies_and_disposes_rules_without_tool_calls(self):
        if not shutil.which('node'):self.skipTest('node missing')
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.store.data_dir,auth_enabled=False);server.start_background()
        entry=(Path(__file__).resolve().parent.parent/'lib/host-runtime.js').as_uri()
        script='''import {createHostRuntime} from ENTRY;
const hooks={},effects=[];let sections=0,contexts=0;
const agent={status:'idle',session:{id:'chat-A',cwd:WORKSPACE},ctx:{systemPrompt:{section(){sections++;return()=>sections--},context(){contexts++;return()=>contexts--}}}};
const ctx={on(k,v){hooks[k]=v},effect(f){effects.push(f)}};
createHostRuntime(ctx,{host:'127.0.0.1',port:PORT,token:()=>null});
await hooks['agent/created']({agent});
const base='http://127.0.0.1:PORT';
const post=async(path,x)=>{const r=await fetch(base+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(x)});if(!r.ok)throw Error(await r.text());return r.json()};
const hs=await(await fetch(base+'/api/hosts')).json();const h=hs.hosts.find(x=>x.external_session_id==='chat-A');
const task=await post('/api/tasks',{host_key:h.host_key,title:'native',objective:'native',request_id:'native-create',expected_binding_revision:h.binding_revision,expected_epoch:h.activation_epoch});
await hooks['agent/pre-step']({agent},async()=>{});
if(sections!==1||contexts!==1)throw Error('task rules not installed');
let b=await(await fetch(base+'/api/hosts/'+h.host_key+'/binding')).json();
if(b.mode!=='active')throw Error('not active');
await post('/api/tasks/'+task.task_id+'/actions',{action:'stop',request_id:'native-stop',expected_binding_revision:b.host.binding_revision,expected_epoch:b.host.activation_epoch,expected_run_id:b.host.active_run_id});
await hooks['agent/pre-step']({agent},async()=>{});
if(sections!==0||contexts!==0)throw Error('rules leaked after stop');
for(const f of effects){const d=f();if(typeof d==='function')d()}
console.log('NO_TOOL_PROMPT_LIFECYCLE_PASS');'''.replace('ENTRY',json.dumps(entry)).replace('WORKSPACE',json.dumps(str(self.ws))).replace('PORT',str(server.port))
        try:
            result=subprocess.run(['node','--input-type=module','-e',script],capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('NO_TOOL_PROMPT_LIFECYCLE_PASS',result.stdout)
        finally:server.close()

    def test_native_plugin_routes_parent_calls_with_native_ids(self):
        if not shutil.which('node'):self.skipTest('node missing')
        tid=self.create();self.plan(tid)
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.store.data_dir,auth_enabled=False);server.start_background()
        # Let the new runtime establish its own ownership lease.
        with self.rt.tx():
            h=self.rt.data('hosts',self.host);h['connected_at']=0;self.rt.put('hosts',self.host,h)
        entry=(Path(__file__).resolve().parent.parent/'lib/index.js').as_uri()
        script='''import {apply} from ENTRY;
const hooks={},effects=[];const ctx={on(k,v){hooks[k]=v},effect(f){effects.push(f)}};
const agent={status:'idle',session:{id:'chat-A',cwd:WORKSPACE},ctx:{systemPrompt:{section(){return()=>{}},context(){return()=>{}}}}};
apply(ctx,{host:'127.0.0.1',port:PORT,autoStart:false,taskRuntime:true,localLoopbackNoAuth:true});
await hooks['agent/created']({agent});
const exec={agent,name:'pwsh',arguments:{command:'echo test'},callId:'dsh-call-123',parent:'ptc-root'};
const decision=await hooks['tools/pre-execute'](exec,async()=>({kind:'allow'}));
if(decision.kind!=='allow')throw Error(JSON.stringify(decision));
hooks['tools/result'](exec,{content:[{type:'text',text:'done'}]});
let found=false;for(let i=0;i<30;i++){
 const state=await(await fetch('http://127.0.0.1:PORT/api/tasks/TID/export')).json();
 if(state.calls.some(c=>c.dsh_call_id==='dsh-call-123'&&c.done)){found=true;break}
 await new Promise(r=>setTimeout(r,50));
}
for(const f of effects){const d=f();if(typeof d==='function')d()}
if(!found)throw Error('native result not recorded');console.log('TASK_NATIVE_PARENT_RESULT_PASS');'''.replace('ENTRY',json.dumps(entry)).replace('WORKSPACE',json.dumps(str(self.ws))).replace('PORT',str(server.port)).replace('TID',tid)
        try:
            result=subprocess.run(['node','--input-type=module','-e',script],capture_output=True,text=True,timeout=15)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('TASK_NATIVE_PARENT_RESULT_PASS',result.stdout)
        finally:server.close()
