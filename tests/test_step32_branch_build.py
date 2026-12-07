import copy,hashlib,json,sqlite3,unittest
import os
from pathlib import Path
import sys
if __package__:sys.path.insert(0,str(Path(__file__).resolve().parent))
from unittest.mock import patch
import test_translator_continuation_brief as reader_fixture
import test_checkpoint_freeze as bridge_fixture
from trusted_readers import TrustedReaders,BranchConflict
from anchor_branches import AnchorBranches
from checkpoint_freeze import digest
from server import BridgeServer,load_reader_sources
from urllib.request import Request,urlopen
from urllib.error import HTTPError


class BranchBuildTests(unittest.TestCase):
    def setUp(self):
        self.r=reader_fixture.BriefContractTests();self.r.setUp()
        self.b=bridge_fixture.CheckpointFreezeTests();self.b.setUp()
        self.cid=self.b.plan()['checkpoint_id'];self.root=Path(self.b.tmp.name)/'branches'
        self.readers=TrustedReaders(self.b.store)
        self.readers.register('test',self.r.store.path,parent_task_id=self.b.tid,parent_workspace=str(self.b.ws))
        self.service=AnchorBranches(self.b.store,self.readers,self.root)
    def tearDown(self):self.r.tearDown();self.b.tearDown()
    def test_startup_discovers_default_reader_config(self):
        cfg=dict(auto=dict(snapshot_db_path=str(self.r.store.path)))
        (self.b.store.data_dir/'reader-sources.json').write_text(json.dumps(cfg),encoding='utf-8')
        with patch.dict(os.environ,{'HLB_READER_SOURCES_CONFIG':''}):
            server=BridgeServer(port=0,data_dir=self.b.store.data_dir,auth_enabled=False)
        server.start_background()
        try:
            with urlopen(server.base_url+'/api/branches/sources') as response:value=json.load(response)
            self.assertEqual(value['sources'][0]['source_id'],'auto');self.assertTrue(value['sources'][0]['available'])
            self.assertTrue(value['sources'][0]['anchors'])
        finally:server.close()
    def test_startup_cli_env_precedence_and_link_rejection(self):
        root=self.b.store.data_dir
        files=[root/'reader-sources.json',root/'env.json',root/'cli.json']
        for i,p in enumerate(files):p.write_text(json.dumps({str(i):{}}),encoding='utf-8')
        with patch.dict(os.environ,{'HLB_READER_SOURCES_CONFIG':str(files[1])}):
            self.assertEqual(load_reader_sources(root),{'1':{}})
            self.assertEqual(load_reader_sources(root,str(files[2])),{'2':{}})
            with self.assertRaises(FileNotFoundError):load_reader_sources(root,str(root/'missing.json'))
        # Exercise the common no-links guard without requiring Windows symlink privileges.
        import continuation_build
        original=continuation_build._is_link
        with patch.dict(os.environ,{'HLB_READER_SOURCES_CONFIG':''}),patch('continuation_build._is_link',side_effect=lambda p:p==files[0] or original(p)):
            with self.assertRaisesRegex(ValueError,'linked/reparse'):load_reader_sources(root)
        with patch('continuation_build._is_link',side_effect=lambda p:p==files[2] or original(p)):
            with self.assertRaisesRegex(ValueError,'linked/reparse'):load_reader_sources(root,str(files[2]))
    def body(self,request='create-one',mode='L1_context_only',guidance='',**extra):
        preview=self.readers.read('test',self.r.anchor['anchor_id'],guidance=guidance,mode=mode)['brief']
        return dict(request_id=request,source_id='test',anchor_id=self.r.anchor['anchor_id'],mode=mode,guidance=guidance,
                    expected_brief_digest=preview['brief_digest'],expected_binding_digest=preview['binding_digest'],**extra)
    def l2(self):
        a=self.r.anchor;i=a['identity'];context=self.b.report(self.cid)['context']
        binding=dict(anchor_id=a['anchor_id'],snapshot_id=a['snapshot_id'],scope_id=a['scope_id'],dataset_id=i['dataset_id'],
                     tree_run_id=i['tree_run_id'],replay_generation=i['replay_generation'],snapshot_seq=a['snapshot_seq'],
                     parent_task_id=self.b.tid,checkpoint_id=self.cid,freeze_sha256=digest(context))
        self.readers.sources['test']['checkpoint_bindings'][a['anchor_id']]=binding
        return binding
    def test_l1_single_publish_and_draft_preserves_parent(self):
        before=self.b.rt.binding(self.b.host);parent=(self.b.ws/'main.txt').read_bytes()
        body=self.body();op=self.service.create(body);self.assertEqual(op['status'],'waiting_host',op)
        self.assertTrue(op['workspace_not_restored']);self.assertFalse(op['restore_verified'])
        self.assertEqual(list(Path(op['workspace_dir']).iterdir()),[])
        self.assertEqual(self.b.rt.task(op['task_id'])['lifecycle'],'draft')
        self.assertEqual(self.b.rt.task(op['task_id'])['run_ids'],[])
        self.assertEqual(before,self.b.rt.binding(self.b.host));self.assertEqual(parent,(self.b.ws/'main.txt').read_bytes())
        self.assertEqual(op,self.service.create(body));self.assertEqual(len(self.b.rt.list_tasks()),2)
    def test_double_digest_and_untrusted_paths_rejected(self):
        b=self.body();b['expected_binding_digest']='0'*64
        with self.assertRaisesRegex(BranchConflict,'binding_digest'):self.service.create(b)
        b=self.body();b['snapshot_db_path']=str(self.r.store.path)
        with self.assertRaisesRegex(BranchConflict,'fields'):self.service.create(b)
        b=self.body();b['source_id']='not-registered'
        with self.assertRaisesRegex(BranchConflict,'not_registered'):self.service.create(b)
        self.assertFalse(self.root.exists())
    def test_reader_rebuild_is_query_only_and_key_is_never_recreated(self):
        b=self.body();before=self.r.store.db.total_changes
        self.readers.rebuild(b);self.assertEqual(self.r.store.db.total_changes,before)
        key=self.r.store.path.parent/'reader-facts.key';key.unlink()
        with self.assertRaisesRegex(ValueError,'key_missing'):self.service.create(b)
        self.assertFalse(key.exists())
    def test_l2_blob_restores_but_not_process(self):
        self.l2();op=self.service.create(self.body(mode='L2_workspace_restorable'))
        self.assertEqual(op['status'],'waiting_host',op);self.assertTrue(op['restore_verified'])
        self.assertEqual((Path(op['workspace_dir'])/'main.txt').read_text(),'before')
        manifest=json.loads(Path(op['manifest_path']).read_text(encoding='utf-8'))
        self.assertEqual(manifest['external_side_effects'],'unknown_not_restored')
        self.assertEqual(manifest['brief']['sections'][5]['content']['restore_level'],'L2_workspace_restorable')
    def test_l2_needs_exact_binding_and_good_blobs(self):
        with self.assertRaisesRegex(BranchConflict,'checkpoint'):self.body(mode='L2_workspace_restorable')
        binding=self.l2();binding['snapshot_seq']+=1
        with self.assertRaisesRegex(ValueError,'binding_mismatch'):self.body(mode='L2_workspace_restorable')
        binding['snapshot_seq']-=1
        with patch.object(self.b.store,'read_blob',side_effect=OSError('missing')):
            with self.assertRaisesRegex(BranchConflict,'checkpoint'):self.body(mode='L2_workspace_restorable')
    def test_each_stage_interruption_retries_one_task(self):
        for stage in ('reserved','staging','verified','published','registered'):
            with self.subTest(stage=stage):
                body=self.body('fault-'+stage)
                def fault(at,op):
                    if at==stage:raise RuntimeError('injected_'+at)
                self.service.fault=fault;failed=self.service.create(body)
                self.assertEqual(failed['status'],'failed');self.service.fault=None
                success=self.service.create(body);self.assertEqual(success['status'],'waiting_host',success)
                self.assertEqual(failed['task_id'],success['task_id']);self.assertEqual(success,self.service.create(body))
        self.assertEqual(len(self.b.rt.list_tasks()),6)
    def test_different_intent_same_request_rejected(self):
        body=self.body();self.service.create(body);body['title']='different'
        with self.assertRaisesRegex(BranchConflict,'different_branch_intent'):self.service.create(body)
    def test_unknown_extra_staging_file_and_bad_target_rejected(self):
        b=self.body(target_dir=str(Path(self.b.tmp.name)/'escape'))
        with self.assertRaisesRegex(BranchConflict,'outside_configured'):self.service.create(b)
        b=self.body()
        def fault(stage,op):
            if stage=='staging':
                (Path(op['staging_root'])/'extra').write_text('no');raise RuntimeError('injected')
        self.service.fault=fault;self.service.create(b);self.service.fault=None
        failed=self.service.create(b);self.assertEqual(failed['status'],'failed');self.assertIn('extra_branch',failed['error'])
    def test_l1_explicit_existing_workspace_never_written(self):
        other=Path(self.b.tmp.name)/'explicit';other.mkdir();(other/'keep').write_text('same')
        op=self.service.create(self.body(workspace_dir=str(other)))
        self.assertEqual(op['status'],'waiting_host',op);self.assertEqual(op['workspace_dir'],str(other))
        self.assertEqual((other/'keep').read_text(),'same')
    def test_workspace_overlap_parent_rejected(self):
        with self.assertRaisesRegex(BranchConflict,'overlap_parent'):self.service.create(self.body(workspace_dir=str(self.b.ws)))
    def test_protected_paths_remap_frozen_contract(self):
        r=self.r;contract=dict(version=4,protected_paths=[str(self.b.ws/'main.txt'),str(Path(self.b.tmp.name)/'external')],acceptance=[])
        snap=copy.deepcopy(r.snap)
        for k in ('snapshot_id','scope_id','ordinal','previous_snapshot_id'):snap.pop(k,None)
        snap['contract']=contract;snap['identity']['tree_run_id']+='-contract-fixture'
        saved=r.store.append(snap);snap=r.store.get(saved['snapshot_id']);r.services.on_snapshot(snap['snapshot_id'])
        r.anchor=r.services.anchors.create(snap,'C01')
        op=self.service.create(self.body());self.assertEqual(op['status'],'waiting_host',op)
        inherited=self.b.rt.task(op['task_id'])['control_contract']
        self.assertIn(str(Path(op['workspace_dir'])/'main.txt').lower(),[x.lower() for x in inherited['protected_paths']]);self.assertEqual(inherited['version'],4)
    def test_start_requires_bind_to_matching_empty_host(self):
        op=self.service.create(self.body());rt=self.b.rt;t=rt.task(op['task_id']);h=rt.data('hosts',t['host_key'])
        with self.assertRaisesRegex(ValueError,'bind this branch'):rt.action(t['task_id'],'start','not-bound',h['binding_revision'],None)
        wrong=rt.register('wrong',workspace_dir=str(self.b.ws))
        with self.assertRaisesRegex(ValueError,'isolated'):rt.bind_branch(t['task_id'],wrong['host_key'],'bind-wrong',wrong['binding_revision'])
        good=rt.register('new',workspace_dir=op['workspace_dir']);rt.bind_branch(t['task_id'],good['host_key'],'bind-good',good['binding_revision'])
        started=rt.action(t['task_id'],'start','explicit-start',good['binding_revision'],None)
        self.assertEqual(started['task_id'],t['task_id'])
    def test_context_branch_without_native_parent_is_bindable(self):
        self.readers.sources['test']['parent_task_id']=None
        op=self.service.create(self.body());self.assertEqual(op['status'],'waiting_host',op)
        t=self.b.rt.task(op['task_id']);self.assertIsNone(t['origin_task_id']);self.assertTrue(t['branch_source'])
        host=self.b.rt.register('context-only-host',workspace_dir=op['workspace_dir'])
        self.b.rt.bind_branch(t['task_id'],host['host_key'],'context-bind',host['binding_revision'])
    def test_overflow_published_under_same_manifest_inventory(self):
        facts=copy.deepcopy(self.r.facts);facts['unresolved_issues']=[dict(id=str(i),seq=2,diagnostic='issue '+str(i)+'x'*300,source_refs=['E2:0'],occurrences=1,http=[]) for i in range(100)]
        with self.r.store.db:self.r.store.db.execute('UPDATE reader_facts SET body=?,hash=? WHERE snapshot_id=?',(json.dumps(facts,ensure_ascii=False),digest(facts),self.r.snap['snapshot_id']))
        op=self.service.create(self.body());self.assertEqual(op['status'],'waiting_host',op)
        manifest=json.loads(Path(op['manifest_path']).read_text(encoding='utf-8'));self.assertTrue(manifest['overflow_manifest'])
        for item in manifest['overflow_manifest']:
            data=(Path(op['branch_root'])/item['path']).read_bytes();self.assertEqual(len(data),item['bytes']);self.assertEqual(hashlib.sha256(data).hexdigest(),item['sha256'])
        self.service._verify(Path(op['branch_root']),self.service._load(op['request_id']))
    def test_persisted_bundle_tamper_is_not_resumed(self):
        body=self.body();self.service.fault=lambda stage,op:(_ for _ in ()).throw(RuntimeError('fault')) if stage=='reserved' else None
        self.service.create(body);self.service.fault=None
        row=self.b.rt.db.execute('SELECT data FROM continuation_builds WHERE id=?',(body['request_id'],)).fetchone();op=json.loads(row['data']);op['bundle']['manifest']['workspace_dir']='C:/not-the-approved-workspace'
        self.b.rt.db.execute('UPDATE continuation_builds SET data=? WHERE id=?',(json.dumps(op),body['request_id']))
        with self.assertRaisesRegex(BranchConflict,'manifest_binding'):self.service.create(body)
    def test_handoff_changed_after_create_blocks_binding(self):
        op=self.service.create(self.body());Path(op['handoff_path']).write_text('tampered')
        host=self.b.rt.register('cannot-bind',workspace_dir=op['workspace_dir'])
        with self.assertRaisesRegex(BranchConflict,'handoff_changed'):self.b.rt.bind_branch(op['task_id'],host['host_key'],'bad-handoff',host['binding_revision'])
    def test_server_rebuild_and_build_endpoints(self):
        server=BridgeServer(port=0,data_dir=self.b.store.data_dir,auth_enabled=False,reader_sources=dict(test=dict(snapshot_db_path=str(self.r.store.path),parent_task_id=self.b.tid,parent_workspace=str(self.b.ws))))
        server.app.anchor_branches.root=self.root;server.start_background()
        def post(path,body):
            try:
                with urlopen(Request(server.base_url+path,data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})) as response:return response.status,json.load(response)
            except HTTPError as e:return e.code,json.load(e)
        try:
            status,value=post('/api/branches/from-anchor',dict(self.body(),expected_brief_digest='0'*64));self.assertEqual(status,409,value)
            status,value=post('/api/branches/from-anchor',self.body());self.assertEqual(status,201,value)
            with urlopen(server.base_url+'/api/branches/builds/create-one') as response:self.assertEqual(json.load(response)['task_id'],value['task_id'])
        finally:server.close()

if __name__=='__main__':unittest.main()
