import concurrent.futures
import tempfile
from pathlib import Path
import unittest
import json
import subprocess
import shutil
from server import BridgeServer
from store import BridgeStore
from brancher import create_branch


class ManagedPlanningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)/'ws'
        self.ws.mkdir()
        (self.ws/'main.txt').write_text('baseline')
        self.s = BridgeStore(Path(self.tmp.name)/'rt')
        self.sid = self.s.create_session(workspace_dir=str(self.ws), external_session_id='managed-native')['session_id']
        self.p = self.s.planning
        self.p.configure(self.sid, discovery_budget=2)

    def tearDown(self):
        self.tmp.cleanup()

    def steps(self, *ids):
        return [dict(step_id=i, title=i, done_when='done') for i in (ids or ('S1','S2'))]

    def plan(self):
        return self.p.plan(self.sid, self.steps(), 0)

    def decide(self, result, action='continue', key='d1', **kw):
        return self.p.decide(self.sid, result['checkpoint_id'], result['workflow']['revision'], action, key, **kw)

    def gate(self, name='pwsh'):
        return self.s.handle_pre_tool(session_id=self.sid, tool_name=name)['allow']

    def test_discovery_budget_and_parallel_admission(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda _:self.gate('read'),range(10)))
        self.assertEqual(sum(results),2)
        self.assertFalse(self.gate())
        self.assertFalse(self.gate('todo_write'))

    def test_review_revise_and_stale_approval(self):
        r=self.plan()
        self.assertFalse(self.gate())
        self.decide(r,'revise_review',one_shot='change',persistent=['no db'])
        self.assertFalse(self.gate())
        r2=self.p.plan(self.sid,self.steps(),1)
        with self.assertRaises(ValueError):self.decide(r,key='old')
        self.assertFalse(self.gate())
        self.decide(r2,key='d2')
        self.assertTrue(self.gate())
        # Replayed old decision is idempotent and does not rewind the workflow.
        self.decide(r,'revise_review',one_shot='change',persistent=['no db'])
        self.assertEqual(self.p.get(self.sid)['phase'],'running')

    def test_revise_continue_requires_valid_new_plan(self):
        r=self.plan();self.decide(r,'revise_continue')
        self.assertFalse(self.gate())
        with self.assertRaises(ValueError):self.p.plan(self.sid,self.steps(*['S%d'%i for i in range(1,8)]),1)
        self.assertFalse(self.gate())
        r2=self.p.plan(self.sid,self.steps(),1)
        self.assertFalse(r2['waiting_human'])
        self.assertTrue(self.gate())

    def test_multi_step_window_roll_and_fork_frozen_state(self):
        r=self.plan();self.decide(r)
        with self.assertRaises(ValueError):self.p.plan(self.sid,self.steps('S3'),1,True)
        cid=self.p.checkpoint(self.sid,1,[dict(step_id=i,status='completed',summary='done') for i in ('S1','S2')],title='batch',problem='p',plan='next')
        self.assertEqual(len(self.p.get(self.sid)['batches']),1)
        self.assertFalse(self.gate())
        w=self.p.get(self.sid)
        self.p.decide(self.sid,cid,1,'continue','d2')
        r2=self.p.plan(self.sid,self.steps('S3'),1,True)
        self.assertEqual(r2['workflow']['window'],2)
        self.assertFalse(self.gate())
        child=create_branch(self.s,self.sid,cid)
        inherited=self.p.get(child['session_id'])
        self.assertEqual(inherited['revision'],1)
        self.assertEqual(inherited['window'],1)
        self.assertEqual(inherited['steps'][0]['status'],'completed')
        self.assertEqual(inherited['phase'],'revising')

    def test_manual_pause_cannot_be_bypassed(self):
        r=self.plan();self.decide(r);self.s.request_manual_pause(self.sid)
        self.assertFalse(self.gate())
        with self.assertRaises(ValueError):
            self.s.submit_checkpoint(session_id=self.sid,title='fake',problem='p',plan='p',blocking=False)
        self.assertFalse(self.gate())
        with self.assertRaises(ValueError):self.p.progress(self.sid,1,['S1'])

    def test_persistence_and_once_ack(self):
        r=self.plan();self.decide(r,persistent=['no db'],one_shot='check')
        w=self.p.get(self.sid);ids=[g['id'] for g in w['guidance']]
        self.p.progress(self.sid,1,ack_ids=[ids[0]])
        again=BridgeStore(self.s.data_dir)
        self.assertTrue(again.planning.get(self.sid)['guidance'][0]['acknowledged'])
        self.assertEqual(again.planning.get(self.sid)['phase'],'running')

    def test_pre_reserves_action_budget(self):
        r=self.plan();self.decide(r)
        self.s.update_mode(self.sid,mode='auto_step',max_ops_without_card=2)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda _:self.gate(),range(10)))
        self.assertEqual(sum(results),2)

    def test_native_parent_call_is_not_skipped(self):
        if not shutil.which('node'):
            self.skipTest('node not installed')
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.s.data_dir,auth_enabled=False)
        server.start_background()
        entry=(Path(__file__).resolve().parent.parent/'lib/index.js').as_uri()
        script='''import {apply} from ENTRY;
const hooks={};apply({on(k,v){hooks[k]=v},effect(){}},{taskRuntime:false,autoStart:false,port:PORT,localLoopbackNoAuth:true});
const result=await hooks['tools/pre-execute']({name:'pwsh',arguments:{command:'echo forbidden'},parent:'ptc-batch',agent:{session:{id:'managed-native'}}},async()=>({kind:'allow'}));
if(result.kind!=='deny')throw new Error('parent call bypassed gate');
console.log('PARENT_GATE_PASS');'''.replace('ENTRY',json.dumps(entry)).replace('PORT',str(server.port))
        try:
            proc=subprocess.run(['node','--input-type=module','-e',script],capture_output=True,text=True,timeout=15)
            self.assertEqual(proc.returncode,0,proc.stdout+proc.stderr)
            self.assertIn('PARENT_GATE_PASS',proc.stdout)
        finally:
            server.close()

    def test_managed_binding_cannot_be_replaced(self):
        with self.assertRaises(ValueError):
            self.s.create_session(external_session_id='managed-native',workspace_dir=str(self.ws))
        with self.assertRaises(ValueError):
            self.s.resolve_or_create_session(session_id='new-unmanaged',external_session_id='managed-native',workspace_dir=str(self.ws))
        self.assertEqual(self.s.resolve_or_create_session(external_session_id='managed-native')['session_id'],self.sid)

    def test_manual_pause_during_revision_prevents_auto_continue(self):
        r=self.plan();self.decide(r,'revise_continue')
        self.s.request_manual_pause(self.sid)
        r2=self.p.plan(self.sid,self.steps(),1)
        self.assertTrue(r2['waiting_human'])
        self.assertFalse(self.gate())

    def test_subagent_control_is_conservative_and_once_context_filtered(self):
        r=self.plan();self.decide(r,one_shot='once')
        self.assertFalse(self.gate('subagent'))
        gid=self.p.context(self.sid)['guidance'][0]['id']
        self.p.progress(self.sid,ack_ids=[gid])
        self.assertEqual(self.p.context(self.sid)['guidance'],[])

    def test_update_limits_does_not_reset_plan(self):
        r=self.plan()
        w=self.p.configure(self.sid,max_steps=6,discovery_budget=7)
        self.assertEqual(w['revision'],1)
        self.assertEqual(w['pending_card'],r['checkpoint_id'])
        self.assertEqual(w['max_steps'],6)
        with self.assertRaises(ValueError):self.p.configure(self.sid,max_steps=1)
        self.assertEqual(self.p.get(self.sid)['max_steps'],6)

    def test_branch_does_not_inherit_post_capture_decision_guidance(self):
        r=self.plan();self.decide(r,one_shot='parent once',persistent=['no db'])
        child=create_branch(self.s,self.sid,r['checkpoint_id'],guidance='child direction')
        cw=self.p.get(child['session_id'])
        self.assertEqual(cw['phase'],'revising')
        texts=[g['text'] for g in self.p.context(child['session_id'])['guidance']]
        self.assertNotIn('no db',texts)
        self.assertIn('child direction',texts)
        self.assertNotIn('parent once',texts)
        self.assertFalse(self.s.handle_pre_tool(session_id=child['session_id'],tool_name='pwsh')['allow'])
        host=self.s.tasks.register('child-chat',workspace_dir=child['workspace_dir'])
        self.s.tasks.bind_branch(child['session_id'],host['host_key'],'bind-child',0)
        h=self.s.tasks.binding(host['host_key'])['host']
        self.s.tasks.action(child['session_id'],'start','start-child',h['binding_revision'],None)
        h=self.s.tasks.binding(host['host_key'])['host']
        self.s.tasks.acknowledge(host['host_key'],h['binding_revision'],False,'child-runtime')
        cr=self.p.plan(child['session_id'],self.steps(),1)
        self.assertTrue(cr['waiting_human'])
        self.assertEqual(self.p.get(self.sid)['phase'],'running')

    def test_malformed_inputs_rejected_without_mutating_state(self):
        with self.assertRaises(ValueError):self.p.plan(self.sid,[1],0)
        self.assertEqual(self.p.get(self.sid)['revision'],0)
        r=self.plan()
        with self.assertRaises(ValueError):self.decide(r,persistent='not a list')
        self.assertEqual(self.p.get(self.sid)['phase'],'awaiting_review')
        self.decide(r)
        with self.assertRaises(ValueError):self.p.checkpoint(self.sid,1,[1],title='bad',problem='p',plan='p')
        self.assertEqual(self.p.get(self.sid)['batches'],[])

    def test_mcp_plan_progress_checkpoint_use_same_gate(self):
        import urllib.request
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=self.s.data_dir,auth_enabled=False)
        server.start_background()
        def rpc(body,session=None):
            headers={'Content-Type':'application/json'}
            if session:headers['Mcp-Session-Id']=session
            request=urllib.request.Request(server.base_url+'/mcp',data=json.dumps(body).encode(),headers=headers)
            with urllib.request.urlopen(request,timeout=10) as response:
                return dict(response.headers),json.loads(response.read())
        try:
            headers,_=rpc({'jsonrpc':'2.0','id':1,'method':'initialize','params':{}})
            msid=headers['Mcp-Session-Id']
            def call(name,args):
                _,response=rpc({'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':name,'arguments':dict(args,session_id=self.sid)}},msid)
                self.assertNotIn('error',response)
                self.assertFalse(response['result'].get('isError'),response)
                return response['result']['structuredContent']
            r=call('hl_plan',dict(base_revision=0,steps=self.steps()))
            self.assertTrue(r['waiting_human'])
            self.assertFalse(server.app.store.handle_pre_tool(session_id=self.sid,tool_name='pwsh')['allow'])
            server.app.store.planning.decide(self.sid,r['checkpoint_id'],1,'continue','http-decision')
            state=call('hl_progress',dict(plan_revision=1,active_step_ids=['S1','S2']))
            self.assertEqual(state['workflow']['active_step_ids'],['S1','S2'])
            r=call('hl_checkpoint',dict(plan_revision=1,updates=[dict(step_id='S1',status='completed',summary='done')],title='batch',problem='p',plan='p',blocking=False,wait_seconds=0))
            self.assertEqual(r['workflow']['phase'],'awaiting_review')
            self.assertEqual(len(server.app.store.planning.get(self.sid)['batches']),1)
            self.assertFalse(server.app.store.handle_pre_tool(session_id=self.sid,tool_name='pwsh')['allow'])
        finally:
            server.close()
