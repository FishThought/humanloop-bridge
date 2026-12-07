import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request
import urllib.error

import continuation_build as build
from brancher import create_branch, get_build, BuildFailure
from store import BridgeStore
from server import BridgeServer


class ContinuationBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        self.ws=self.root/'source'; self.ws.mkdir(); (self.ws/'main.txt').write_text('original')
        self.env=patch.dict(os.environ,{'HLB_BRANCHES_DIR':str(self.root/'branches')}); self.env.start()
        self.store=BridgeStore(self.root/'runtime'); self.rt=self.store.tasks
        self.host=self.rt.register('source-chat',workspace_dir=str(self.ws))['host_key']
        self.sid=self.rt.create(self.host,'source title','source objective','source-create',0)['task_id']
        h=self.rt.binding(self.host)['host']; self.rt.acknowledge(self.host,h['binding_revision'],False,'source-runtime')
        plan=self.store.planning.plan(self.sid,[dict(step_id='S1',title='work',done_when='tested')],0)
        self.store.planning.decide(self.sid,plan['checkpoint_id'],1,'continue','approve',one_shot='once only',persistent=['keep API'])
        self.cid=self.store.planning.checkpoint(self.sid,1,[dict(step_id='S1',status='in_progress',summary='progress')],
            title='checkpoint',problem='p',plan='next')

    def tearDown(self): self.env.stop(); self.tmp.cleanup()

    def create(self,**kw):
        kw.setdefault('request_id','build-one')
        return create_branch(self.store,self.sid,self.cid,**kw)

    def test_layout_manifest_projection_draft_and_parent_preservation(self):
        parent_before={p.name:p.read_bytes() for p in self.ws.iterdir()}
        binding=self.rt.binding(self.host)
        r=self.create(reason='try another approach',relation_type='alternative',guidance='new instruction')
        ws=Path(r['workspace_dir']); handoff=Path(r['handoff_path']).parent
        self.assertEqual(ws.parent/ 'handoff',handoff)
        self.assertEqual(set(p.name for p in handoff.iterdir()),{'manifest.json','HANDOFF_CONTINUATION.md'})
        self.assertEqual(set(p.name for p in ws.iterdir()),{'main.txt'})
        manifest=json.loads(Path(r['manifest_path']).read_text(encoding='utf-8'))
        self.assertEqual(build.digest(manifest),r['manifest_content_digest'])
        self.assertEqual(hashlib.sha256(Path(r['manifest_path']).read_bytes()).hexdigest(),r['manifest_sha256'])
        self.assertEqual(Path(r['handoff_path']).read_text(encoding='utf-8'),build.render_handoff(manifest))
        self.assertEqual(manifest['source']['objective'],'source objective')
        self.assertFalse(manifest['native_context_restored']); self.assertFalse(manifest['environment_verified'])
        child=self.rt.task(r['session_id'])
        self.assertEqual(child['lifecycle'],'draft'); self.assertEqual(child['run_ids'],[])
        self.assertEqual(self.store.planning.get(r['session_id'])['approved_revision'],0)
        self.assertEqual(self.store.planning.get(r['session_id'])['discovered'],0)
        self.assertEqual(r['status'],'waiting_host'); self.assertTrue(r['restore_verified'])
        self.assertEqual(self.rt.binding(self.host)['host']['active_task_id'],binding['host']['active_task_id'])
        self.assertEqual(parent_before,{p.name:p.read_bytes() for p in self.ws.iterdir()})
        self.assertEqual(self.rt.latest_delivery(r['session_id']),None)
        h=self.rt.binding(child['host_key'])['host']
        with self.assertRaisesRegex(ValueError,'bind this branch'):
            self.rt.action(r['session_id'],'start','bad-start',h['binding_revision'],None)

    def test_request_replay_conflict_and_one_event(self):
        a=self.create(); b=self.create()
        self.assertEqual(a,b)
        self.assertEqual(len(self.rt.list_tasks()),2)
        events=[e for e in self.store.read_events(self.sid) if e['type']=='branch_created']
        self.assertEqual(len(events),1)
        with self.assertRaisesRegex(ValueError,'request_id reused'): self.create(guidance='different')
        restarted=BridgeStore(self.root/'runtime')
        self.assertEqual(create_branch(restarted,self.sid,self.cid,request_id='build-one'),a)

    def test_parallel_same_request(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda _:self.create(),range(8)))
        self.assertEqual(len({r['session_id'] for r in results}),1)
        self.assertEqual(self.create()['status'],'waiting_host')
        self.assertEqual(len(self.rt.list_tasks()),2)

    def test_multiple_processes_same_request(self):
        code='''import sys,json
from pathlib import Path
from store import BridgeStore
from brancher import create_branch
s=BridgeStore(Path(sys.argv[1]))
print(json.dumps(create_branch(s,sys.argv[2],sys.argv[3],request_id='build-one')))
'''
        command=[sys.executable,'-B','-c',code,str(self.root/'runtime'),self.sid,self.cid]
        processes=[subprocess.Popen(command,cwd=str(Path(__file__).resolve().parents[1]),stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for _ in range(3)]
        results=[]
        for process in processes:
            stdout,stderr=process.communicate(timeout=30)
            self.assertEqual(process.returncode,0,stderr)
            results.append(json.loads(stdout))
        self.assertEqual(len({r['session_id'] for r in results}),1)
        self.assertEqual(self.create()['status'],'waiting_host')
        self.assertEqual(len(self.rt.list_tasks()),2)

    def test_default_source_volume_and_config(self):
        with patch.dict(os.environ,{'HLB_BRANCHES_DIR':''}):
            r=self.create()
        self.assertEqual(Path(r['branch_root']).parent,self.ws.parent/(self.ws.name+'-humanloop-branches'))
        self.assertEqual(Path(r['branch_root']).anchor,self.ws.anchor)
        other=self.create(request_id='configured')
        self.assertEqual(Path(other['branch_root']).parent,self.root/'branches')

    def test_guidance_selection_does_not_default_inherit_once(self):
        a=self.create(); w=self.store.planning.get(a['session_id'])
        self.assertEqual([g['text'] for g in w['guidance']],['keep API'])
        source=self.store.frozen_checkpoint_context(self.sid,self.cid)['context']['workflow']['guidance']
        once=next(g['id'] for g in source if g['scope']=='once')
        b=self.create(request_id='once',guidance_ids=[once])
        w=self.store.planning.get(b['session_id'])
        self.assertEqual(len(w['guidance']),1); g=w['guidance'][0]
        self.assertEqual(g['text'],'once only'); self.assertTrue(g['active'])
        self.assertFalse(g['acknowledged']); self.assertNotEqual(g['id'],once)
        self.assertEqual(g['source_guidance_id'],once)
        empty=self.create(request_id='empty',guidance_ids=[])
        self.assertEqual(self.store.planning.get(empty['session_id'])['guidance'],[])
        with self.assertRaisesRegex(ValueError,'guidance selected'): self.create(request_id='invalid',guidance_ids=['missing'])

    def test_disk_failure_persisted_no_task_and_retry_same_identity(self):
        fake=type('Usage',(),{'free':0})()
        with patch('continuation_build.shutil.disk_usage',return_value=fake):
            with self.assertRaises(BuildFailure) as caught: self.create()
        op=caught.exception.operation
        self.assertEqual(op['status'],'failed'); self.assertEqual(op['failed_stage'],'preflight')
        self.assertIsNone(self.rt.row('tasks',op['session_id']))
        self.assertFalse(Path(op['branch_root']).exists())
        self.assertEqual(get_build(self.store,'build-one')['session_id'],op['session_id'])
        r=self.create(); self.assertEqual(r['session_id'],op['session_id']); self.assertEqual(r['attempts'],2)

    def test_corrupt_blob_between_validation_and_copy(self):
        original=build._restore
        sha=self.store.get_snapshot_manifest(self.sid,self.cid)['files']['main.txt']['sha256']
        blob=self.store._blob_path(sha); baseline=blob.read_bytes()
        def corrupt(*args): blob.write_bytes(b'bad'); return original(*args)
        with patch('continuation_build._restore',corrupt):
            with self.assertRaises(BuildFailure) as caught: self.create()
        self.assertEqual(caught.exception.operation['failed_stage'],'restoring')
        self.assertIsNone(self.rt.row('tasks',caught.exception.operation['session_id']))
        blob.write_bytes(baseline)
        self.assertEqual(self.create()['session_id'],caught.exception.operation['session_id'])

    def test_existing_roots_parent_overlap_and_target_reservation(self):
        if os.name=='nt':
            with self.assertRaisesRegex(ValueError,'overlap'):
                build._target_path(str(self.ws/'case-variant').swapcase(),self.ws)
        for target in (self.ws,self.root,self.ws/'nested'):
            with self.assertRaisesRegex(ValueError,'overlap'): self.create(target_dir=str(target))
        existing=self.root/'existing'; existing.mkdir(); (existing/'keep').write_text('user')
        with self.assertRaisesRegex(ValueError,'already exists'): self.create(target_dir=str(existing))
        self.assertEqual((existing/'keep').read_text(),'user')
        empty=self.root/'empty'; empty.mkdir()
        with self.assertRaisesRegex(ValueError,'already exists'): self.create(target_dir=str(empty))
        root=str(self.root/'reserved')
        with patch('continuation_build._build_files',side_effect=OSError('injected')):
            with self.assertRaises(BuildFailure): self.create(target_dir=root)
        with self.assertRaisesRegex(ValueError,'reserved by another'):
            self.create(request_id='other-request',target_dir=root)

    def test_publish_never_overwrites_racing_user_directory(self):
        original=build._publish
        def race(src,dest):
            if not dest.name.startswith('.hlb-staging-'):
                dest.mkdir(); (dest/'user.txt').write_text('keep')
            return original(src,dest)
        with patch('continuation_build._publish',race):
            with self.assertRaises(BuildFailure) as caught: self.create()
        op=caught.exception.operation
        self.assertEqual(op['failed_stage'],'publishing')
        self.assertEqual((Path(op['branch_root'])/'user.txt').read_text(),'keep')
        self.assertIsNone(self.rt.row('tasks',op['session_id']))
        with self.assertRaisesRegex(BuildFailure,'not owned'): self.create()

    def test_unexpected_staging_material_is_not_silently_deleted(self):
        original=build._restore
        def extra(store,op,ws): original(store,op,ws); (ws/'unexpected.txt').write_text('user material')
        with patch('continuation_build._restore',extra):
            with self.assertRaises(BuildFailure) as caught: self.create()
        op=caught.exception.operation
        self.assertEqual(op['failed_stage'],'verifying')
        self.assertFalse(Path(op['branch_root']).exists())
        self.assertEqual((Path(op['staging_root'])/'workspace'/'unexpected.txt').read_text(),'user material')

    def test_hardlinked_restored_file_is_rejected_without_parent_change(self):
        original=build._restore
        def linked(store,op,ws):
            original(store,op,ws)
            (ws/'main.txt').unlink(); os.link(str(self.ws/'main.txt'),str(ws/'main.txt'))
        with patch('continuation_build._restore',linked):
            with self.assertRaisesRegex(BuildFailure,'unsafe/linked') as caught: self.create()
        self.assertFalse(Path(caught.exception.operation['branch_root']).exists())
        self.assertEqual((self.ws/'main.txt').read_text(),'original')

    def test_inventory_rejects_cross_platform_escape_and_collision(self):
        entry={'sha256':'0'*64,'size':0}
        for name in ('../escape','/absolute','C:/drive','folder\\escape','x:ads','CON.txt','a.','./a','a//b','.git'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError): build._inventory({name:entry})
        with self.assertRaises(ValueError): build._inventory({'A':entry,'a':entry})
        with self.assertRaises(ValueError): build._inventory({'a':entry,'a/b':entry})
        with self.assertRaisesRegex(ValueError,'git_worktree'): self.create(strategy='git_worktree')

    def test_handoff_read_uses_external_verified_manifest(self):
        r=self.create(guidance_ids=[])
        payload=build.read_branch_handoff(self.store,r['session_id'])
        self.assertEqual(payload['execution_context']['workflow']['guidance'],[])
        self.assertEqual(payload['inherited_guidance'],[])
        self.assertEqual(payload['manifest_path'],r['manifest_path'])
        Path(r['handoff_path']).write_text('tampered')
        with self.assertRaisesRegex(ValueError,'handoff file was modified'): build.read_branch_handoff(self.store,r['session_id'])

    def _crash(self, injection):
        code='''import os,sys
from pathlib import Path
from store import BridgeStore
import continuation_build as b
s=BridgeStore(Path(sys.argv[1]))
INJECTION
b.create_branch(s,sys.argv[2],sys.argv[3],request_id='build-one')
'''.replace('INJECTION',injection)
        result=subprocess.run([sys.executable,'-B','-c',code,str(self.root/'runtime'),self.sid,self.cid],
                              cwd=str(Path(__file__).resolve().parents[1]),capture_output=True,text=True)
        self.assertEqual(result.returncode,73,result.stderr)
        return get_build(self.store,'build-one')

    def test_process_crash_after_publication_resumes_without_duplicate(self):
        op=self._crash("b._register_child=lambda *args: os._exit(73)")
        self.assertEqual(op['stage'],'registering'); self.assertEqual(op['status'],'preparing')
        self.assertTrue(Path(op['workspace_dir']).is_dir()); self.assertIsNone(self.rt.row('tasks',op['session_id']))
        restarted=BridgeStore(self.root/'runtime')
        r=create_branch(restarted,self.sid,self.cid,request_id='build-one')
        self.assertEqual(r['session_id'],op['session_id']); self.assertEqual(r['attempts'],2)
        self.assertEqual(len(restarted.tasks.list_tasks()),2)

    def test_process_crash_in_registration_hides_orphan_and_recovers(self):
        op=self._crash("s.tasks.adopt_branch=lambda *args,**kw: os._exit(73)")
        self.assertTrue(self.store._meta_path(op['session_id']).exists())
        self.assertIsNone(self.rt.row('tasks',op['session_id']))
        self.assertNotIn(op['session_id'],[m['session_id'] for m in self.store.list_sessions()])
        self.assertFalse(self.store.handle_pre_tool(session_id=op['session_id'],tool_name='pwsh')['allow'])
        with self.assertRaisesRegex(ValueError,'not registered'): self.store.planning.configure(op['session_id'])
        with self.assertRaisesRegex(ValueError,'not registered'):
            self.store.submit_checkpoint(session_id=op['session_id'],title='orphan',problem='p',plan='p',_workflow_control=True)
        r=self.create(); self.assertEqual(r['session_id'],op['session_id'])
        self.assertEqual(len(self.rt.list_tasks()),2)

    def test_process_crash_in_atomic_write_cleans_only_owned_temp(self):
        op=self._crash('''import store
original=store._atomic_write_bytes
def interrupted(path,data,mode=0o600):
    if path.name=='main.txt':
        path.parent.mkdir(parents=True,exist_ok=True)
        path.with_name('.main.txt.'+'a'*32+'.tmp').write_bytes(b'partial')
        os._exit(73)
    return original(path,data,mode)
store._atomic_write_bytes=interrupted''')
        self.assertEqual(op['stage'],'restoring')
        r=self.create(); self.assertEqual(r['session_id'],op['session_id'])
        self.assertEqual(set(p.name for p in Path(r['workspace_dir']).iterdir()),{'main.txt'})

    def test_http_replay_status_and_failure_stage(self):
        srv=BridgeServer(host='127.0.0.1',port=0,data_dir=self.root/'runtime',auth_enabled=False)
        srv.start_background()
        def req(method,path,body=None):
            data=json.dumps(body).encode() if body is not None else None
            request=urllib.request.Request(srv.base_url+path,data=data,method=method,headers={'Content-Type':'application/json'})
            with urllib.request.urlopen(request,timeout=10) as response: return response.status,json.load(response)
        try:
            endpoint='/api/sessions/%s/cards/%s/branch'%(self.sid,self.cid)
            status,a=req('POST',endpoint,{'request_id':'via-http'})
            self.assertEqual(status,201); self.assertEqual(a['status'],'waiting_host')
            _,b=req('POST',endpoint,{'request_id':'via-http'}); self.assertEqual(a,b)
            _,c=req('GET','/api/continuations/via-http'); self.assertEqual(a,c)
            with patch('continuation_build._restore',side_effect=OSError('disk error fixture')):
                with self.assertRaises(urllib.error.HTTPError) as caught: req('POST',endpoint,{'request_id':'http-failed'})
            payload=json.load(caught.exception)
            self.assertEqual(caught.exception.code,409); self.assertEqual(payload['operation']['failed_stage'],'restoring')
            _,c=req('GET','/api/continuations/http-failed'); self.assertEqual(c['status'],'failed')
        finally: srv.close()


if __name__=='__main__': unittest.main()
