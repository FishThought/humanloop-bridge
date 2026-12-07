"""Pinned semantic handoff + isolated draft build, never dispatches a model."""
import copy
import hashlib
import json
import os
import re
import shutil
import stat
import uuid
from pathlib import Path,PurePosixPath
from distiller.signals import digest,wire
from continuation_build import _schema,_build_lock,_no_links,_is_link,_inventory,_publish
from translator.brief_budget import overflow_bytes,validate_bound_brief
from translator.continuation_contract import remap_protected_paths
from trusted_readers import BranchConflict

FIELDS={'request_id','source_id','anchor_id','expected_brief_digest','expected_binding_digest','mode','target_dir','workspace_dir',
        'guidance','include_postscript','postscript_snapshot_id','title','reason'}


def sha(data):return hashlib.sha256(data).hexdigest()


class AnchorBranches:
    def __init__(self,store,readers,root=None):
        self.store=store;self.readers=readers
        self.root=Path(root or os.environ.get('HLB_BRANCHES_DIR') or store.data_dir.parent/'branches').absolute()
        _no_links(self.root);self.fault=None
        with store.tasks.tx():_schema(store)
        store.tasks.branch_start_guard=self.assert_ready

    def assert_ready(self,task_id):
        task=self.store.tasks.task(task_id);op=self._load(task['branch_build_request_id'])
        if op['status']!='waiting_host' or op['stage']!='registered':raise BranchConflict('branch_build_not_registered')
        root=Path(op['branch_root']);_no_links(root);workspace=Path(op['workspace_dir']);_no_links(workspace)
        if not workspace.is_dir():raise BranchConflict('branch_workspace_missing')
        expected=self._handoff(op);expected['.hlb-owner.json']=wire(self._owner(op)).encode()
        for name,data in expected.items():
            path=root/PurePosixPath(name);_no_links(path)
            if not path.is_file() or path.stat().st_size!=len(data) or path.read_bytes()!=data:raise BranchConflict('branch_handoff_changed_requires_review')

    def _load(self,request_id):
        row=self.store.tasks.db.execute('SELECT data,fingerprint,target FROM continuation_builds WHERE id=?',(request_id,)).fetchone()
        if not row:raise KeyError('branch_build_not_found')
        op=json.loads(row['data'])
        if op.get('kind')!='anchor-v2':raise BranchConflict('request_id_reserved_by_other_builder')
        if digest(op['intent'])!=row['fingerprint'] or op['request_id']!=request_id or str(Path(op['branch_root']).resolve())!=row['target']:raise BranchConflict('branch_build_record_integrity_error')
        manifest=op['bundle']['manifest']
        if digest(manifest)!=op['intent'].get('manifest_digest') or manifest['task_id']!=op['task_id'] or manifest['branch_root']!=op['branch_root'] or manifest['workspace_dir']!=op['workspace_dir']:raise BranchConflict('branch_manifest_binding_error')
        if op['staging_root']!=str(Path(op['branch_root']).with_name('.'+Path(op['branch_root']).name+'.staging-'+op['branch_id'])):raise BranchConflict('branch_staging_binding_error')
        request=op['intent']['request']
        validate_bound_brief(dict(manifest['brief'],overflow_records=op['bundle']['overflow_records']),request['expected_brief_digest'],request['expected_binding_digest'])
        return op

    def _save(self,op):
        with self.store.tasks.tx():self.store.tasks.db.execute('UPDATE continuation_builds SET data=? WHERE id=?',(wire(op),op['request_id']))

    @staticmethod
    def public(op):
        return {k:copy.deepcopy(v) for k,v in op.items() if k not in ('bundle','intent')}

    def get(self,request_id):return self.public(self._load(request_id))

    def _validate(self,body):
        if not isinstance(body,dict) or set(body)-FIELDS:raise BranchConflict('invalid_branch_fields')
        for k in ('request_id','source_id','anchor_id','expected_brief_digest','expected_binding_digest','mode'):
            if not isinstance(body.get(k),str) or not body[k]:raise BranchConflict('branch_'+k+'_required')
        if len(body['request_id'])>128:raise BranchConflict('branch_request_id_limit')
        if body['mode'] not in ('L1_context_only','L2_workspace_restorable'):raise BranchConflict('invalid_restore_mode')
        for k,limit in (('guidance',2000),('title',160),('reason',2000)):
            if k in body and (not isinstance(body[k],str) or len(body[k])>limit):raise BranchConflict('invalid_branch_'+k)
        for k in ('target_dir','workspace_dir','postscript_snapshot_id'):
            if k in body and (not isinstance(body[k],str) or not body[k] or '\0' in body[k]):raise BranchConflict('invalid_branch_'+k)
        if 'include_postscript' in body and type(body['include_postscript']) is not bool:raise BranchConflict('invalid_postscript_selection')
        return dict(body)

    def _reserve(self,body):
        rt=self.store.tasks;request=body['request_id']
        with rt.tx():
            row=rt.db.execute('SELECT fingerprint,data FROM continuation_builds WHERE id=?',(request,)).fetchone()
            if row:
                op=self._load(request)
                if op['intent']['request']!=body:raise BranchConflict('request_id_reused_with_different_branch_intent')
                return op
            prepared=self.readers.rebuild(body);brief=prepared['brief'];source=prepared['source'];snapshot=prepared['snapshot']
            parent=source.get('parent_task_id');workspace=source.get('parent_workspace')
            restoration=brief['restoration'];files={}
            if body['mode']=='L2_workspace_restorable':
                parent=restoration['parent_task_id'];cid=restoration['checkpoint_id']
                from checkpoint_freeze import read_frozen_context
                with self.store.lock:
                    frozen=read_frozen_context(self.store,parent,cid,verify_blobs=True)
                    manifest=self.store.get_snapshot_manifest(parent,cid)
                    if not frozen['standard_continuation_allowed'] or digest(frozen['context'])!=restoration['freeze_sha256'] or digest(manifest)!=frozen['context']['workspace_manifest_sha256']:raise BranchConflict('checkpoint_changed_during_branch_reservation')
                    workspace=manifest['workspace_dir'];files=copy.deepcopy(manifest['files'])
                _inventory(files)
                if len(files)>10000 or sum(x['size'] for x in files.values())>256*1024*1024:raise BranchConflict('branch_workspace_restore_limit')
                if any(PurePosixPath(n).name.lower() in ('reader-facts.key','auth.token','bridge.json') for n in files):raise BranchConflict('private_bridge_identity_not_restorable')
            bid='br-'+uuid.uuid4().hex[:12];sid='hl-'+uuid.uuid4().hex[:12]
            raw=body.get('target_dir') or str(self.root/bid)
            if not isinstance(raw,str) or not Path(raw).is_absolute():raise BranchConflict('absolute_branch_target_required')
            root=Path(raw).absolute();_no_links(root)
            if self.root.resolve() not in root.resolve().parents:raise BranchConflict('branch_target_outside_configured_root')
            if root.exists():raise BranchConflict('branch_target_already_exists')
            if rt.db.execute('SELECT 1 FROM continuation_builds WHERE target=?',(str(root.resolve()),)).fetchone():raise BranchConflict('branch_target_already_reserved')
            active_ws=root/'workspace'
            if body.get('workspace_dir'):
                if body['mode']!='L1_context_only':raise BranchConflict('l2_external_workspace_forbidden')
                active_ws=Path(body['workspace_dir']).absolute();_no_links(active_ws)
                if not Path(body['workspace_dir']).is_absolute() or not active_ws.is_dir():raise BranchConflict('explicit_existing_workspace_required')
                if root.resolve()==active_ws.resolve() or root.resolve() in active_ws.resolve().parents or active_ws.resolve() in root.resolve().parents:raise BranchConflict('branch_workspace_overlap')
            if workspace:
                p=Path(workspace).resolve()
                for q in (root.resolve(),active_ws.resolve()):
                    if p==q or p in q.parents or q in p.parents:raise BranchConflict('branch_must_not_overlap_parent_workspace')
            rawcontract=snapshot.get('contract') or snapshot.get('task',{}).get('contract') or {}
            contract=brief['sections'][0]['content'].get('contract') or {}
            paths=rawcontract.get('protected_paths',[])
            if paths!=contract.get('protected_paths',[]):raise BranchConflict('protected_path_redaction_requires_manual_review')
            if paths and not workspace:raise BranchConflict('frozen_parent_workspace_required_for_protected_paths')
            mapped=remap_protected_paths(paths,workspace or str(active_ws),str(active_ws))
            frozen=dict(contract);frozen['protected_paths']=mapped['protected_paths'];frozen.setdefault('version',0)
            if type(frozen['version']) is not int or frozen['version']<0:raise BranchConflict('invalid_frozen_contract_version')
            overflow=overflow_bytes(brief)
            manifest_brief={k:v for k,v in brief.items() if k!='overflow_records'}
            bundle=dict(schema='humanloop.anchor-branch/v1',branch_id=bid,task_id=sid,
                branch_root=str(root),workspace_dir=str(active_ws),
                parent_anchor_id=body['anchor_id'],source_id=body['source_id'],cutoff_seq=brief['cutoff_seq'],
                source_snapshot_id=brief['source_snapshot_id'],contract_version=contract.get('version'),
                restore_level=body['mode'],workspace_not_restored=body['mode']=='L1_context_only',
                external_side_effects='unknown_not_restored',brief=manifest_brief,restore_files=copy.deepcopy(files),
                frozen_contract=frozen,protected_paths_mapping=dict(original=paths,**mapped),
                overflow_manifest=[dict(path='handoff/overflow/'+h+'.json',bytes=len(b),sha256=sha(b)) for h,b in sorted(overflow.items())],
                startup='先只读核对当前磁盘和交接文件；此分支不恢复进程、外部服务或浏览器登录态。',
                evidence_scope='anchor_facts_are_historical_not_new_branch_results')
            intent=dict(request=body,contract=frozen,mapping=mapped,brief_digest=brief['brief_digest'],binding_digest=brief['binding_digest'],manifest_digest=digest(bundle))
            op=dict(kind='anchor-v2',request_id=request,branch_id=bid,task_id=sid,session_id=sid,parent_task_id=parent,
                branch_root=str(root),staging_root=str(root.with_name('.'+root.name+'.staging-'+bid)),workspace_dir=str(active_ws),
                handoff_path=str(root/'handoff/HANDOFF_CONTINUATION.md'),manifest_path=str(root/'handoff/manifest.json'),
                status='preparing',stage='reserved',intent=intent,bundle=dict(manifest=bundle,overflow_records=brief['overflow_records']),
                title=body.get('title') or '上下文分支 '+bid,workspace_not_restored=bundle['workspace_not_restored'],
                restore_level=body['mode'],restore_verified=False,source_id=body['source_id'],parent_anchor_id=body['anchor_id'])
            rt.db.execute('INSERT INTO continuation_builds VALUES (?,?,?,?)',(request,digest(intent),str(root.resolve()),wire(op)))
            return op

    def _stage(self,op,name):
        op.update(stage=name,status='waiting_host' if name=='registered' else 'preparing');op.pop('error',None);op.pop('failed_stage',None);self._save(op)
        if self.fault:self.fault(name,copy.deepcopy(self.public(op)))

    @staticmethod
    def _owner(op):return dict(schema='anchor-branch-owner/v1',request_id=op['request_id'],branch_id=op['branch_id'],intent_sha256=digest(op['intent']))

    def _handoff(self,op):
        manifest=op['bundle']['manifest'];brief=manifest['brief']
        text='# 隔离分支交接\n\n'+manifest['startup']+'\n\n'+brief['preview']
        if brief.get('postscript'):text+='\n\n## 事后附加排坑（不属于历史事实）\n'+wire(brief['postscript'])
        text+='\n\n恢复等级：'+manifest['restore_level']+'；外部副作用：unknown_not_restored。\n先提交本分支计划等待审批，不能沿用父任务批准。\n'
        result={'handoff/manifest.json':(wire(manifest)+'\n').encode(),'handoff/HANDOFF_CONTINUATION.md':text.encode()}
        for h,rows in op['bundle']['overflow_records'].items():result['handoff/overflow/'+h+'.json']=wire(rows).encode()
        return result

    def _expected(self,op):
        expected={'workspace/'+p:(v['sha256'],v['size']) for p,v in op['bundle']['manifest']['restore_files'].items()}
        expected.update({p:(sha(b),len(b)) for p,b in self._handoff(op).items()})
        expected['.hlb-owner.json']=(sha(wire(self._owner(op)).encode()),len(wire(self._owner(op)).encode()))
        return expected

    def _verify(self,root,op):
        _no_links(root);expected=self._expected(op);allowed={'workspace','handoff','handoff/overflow'};found=set()
        for p in expected:allowed.update(x.as_posix() for x in PurePosixPath(p).parents if x.as_posix()!='.')
        for folder,dirs,names in os.walk(str(root),followlinks=False):
            for name in dirs:
                p=Path(folder)/name
                if _is_link(p) or p.relative_to(root).as_posix() not in allowed:raise BranchConflict('unsafe_or_extra_branch_directory')
            for name in names:
                p=Path(folder)/name;rel=p.relative_to(root).as_posix();st=p.lstat()
                if _is_link(p) or not stat.S_ISREG(st.st_mode) or st.st_nlink>1 or rel not in expected:raise BranchConflict('unsafe_or_extra_branch_file')
                want,size=expected[rel]
                with p.open('rb') as f:data=f.read(size+1)
                if len(data)!=size or sha(data)!=want:raise BranchConflict('branch_file_integrity_mismatch')
                found.add(rel)
        if found!=set(expected):raise BranchConflict('branch_inventory_incomplete')

    def _build(self,op):
        from store import _atomic_write_bytes
        root=Path(op['branch_root']);stage=Path(op['staging_root']);_no_links(root);_no_links(stage)
        root.parent.mkdir(parents=True,exist_ok=True)
        if root.exists():self._verify(root,op);return
        owner=wire(self._owner(op)).encode()
        if stage.exists():
            p=stage/'.hlb-owner.json';_no_links(p)
            if not p.is_file() or p.read_bytes()!=owner:raise BranchConflict('staging_owner_mismatch')
        else:
            bootstrap=stage.with_name(stage.name+'.bootstrap-'+uuid.uuid4().hex);bootstrap.mkdir()
            _atomic_write_bytes(bootstrap/'.hlb-owner.json',owner)
            _publish(bootstrap,stage)
        self._stage(op,'staging')
        for name in ('workspace','handoff'):
            _no_links(stage/name);(stage/name).mkdir(exist_ok=True)
        expected=self._expected(op)
        # Only stale atomic-writer temp files for our known targets may be removed.
        for p in stage.rglob('*.tmp'):
            rel=p.relative_to(stage).as_posix()
            if _is_link(p):raise BranchConflict('linked_staging_temp')
            if any(p.parent.relative_to(stage).as_posix()==str(PurePosixPath(n).parent) and re.fullmatch(r'\.'+re.escape(PurePosixPath(n).name)+r'\.[0-9a-f]{32}\.tmp',p.name) for n in expected):p.unlink()
        required=sum(size for _,size in expected.values())+1024*1024
        if shutil.disk_usage(str(root.parent)).free<required:raise BranchConflict('insufficient_branch_disk_space')
        for name,entry in op['bundle']['manifest']['restore_files'].items():
            data=self.store.read_blob(entry['sha256'])
            if len(data)!=entry['size'] or sha(data)!=entry['sha256']:raise BranchConflict('restoration_blob_corrupt')
            p=stage/'workspace'/PurePosixPath(name);_no_links(p);_atomic_write_bytes(p,data,mode=(int(entry.get('mode',0o644))&0o755)|0o600)
        for name,data in self._handoff(op).items():
            p=stage/PurePosixPath(name);_no_links(p);_atomic_write_bytes(p,data)
        self._verify(stage,op);op['restore_verified']=op['restore_level']=='L2_workspace_restorable';self._stage(op,'verified')
        _no_links(root.parent);_publish(stage,root);self._verify(root,op);self._stage(op,'published')

    def _register(self,op):
        rt=self.store.tasks;sid=op['task_id'];manifest=op['bundle']['manifest'];brief=manifest['brief']
        with rt.tx():
            if rt.row('tasks',sid):
                if rt.task(sid).get('branch_build_request_id')!=op['request_id']:raise BranchConflict('branch_task_identity_collision')
            else:
                if self.store._meta_path(sid).is_file():
                    meta=self.store.get_session(sid)
                    if meta.get('continuation_request_id')!=op['request_id']:raise BranchConflict('branch_session_identity_collision')
                else:
                    self.store.create_session(session_id=sid,workspace_dir=op['workspace_dir'],title=op['title'],
                        parent_session_id=op['parent_task_id'],parent_checkpoint_id=brief['restoration'].get('checkpoint_id'),
                        _construction_request_id=op['request_id'])
                host=rt.register('branch-unbound-'+sid,'branch',op['workspace_dir'],op['title'])
                objective=manifest['startup']+'\n先读取 '+op['handoff_path']+'，再提交本分支计划等待审批。'
                t=dict(task_id=sid,host_key=host['host_key'],title=op['title'],objective=objective,lifecycle='draft',run_ids=[],contextual_input_refs=[],
                    origin_task_id=op['parent_task_id'],branch_source=dict(source_id=op['source_id'],parent_anchor_id=op['parent_anchor_id']),
                    branch_build_request_id=op['request_id'],control_contract=manifest['frozen_contract'])
                meta=self.store.get_session(sid)
                rt.db.execute('INSERT INTO tasks VALUES (?,?,?,?,?)',(sid,host['host_key'],wire(t),None,wire(meta['breakpoint'])))
                self.store.planning.configure(sid,max_steps=5)
            op['manifest_sha256']=sha((Path(op['manifest_path'])).read_bytes());self._stage(op,'registered')

    def create(self,body):
        body=self._validate(body)
        with _build_lock(self.store,'anchor:'+body['request_id']) as acquired:
            if not acquired:
                try:return self.get(body['request_id'])
                except KeyError:return dict(status='preparing',stage='reserving',request_id=body['request_id'])
            op=self._reserve(body)
            if op['stage']=='registered' and op['status']=='waiting_host':return self.public(op)
            try:
                if op['stage']=='reserved':self._stage(op,'reserved')
                self._build(op)
                if op.get('stage') not in ('published','registered'):self._stage(op,'published')
                self._register(op)
            except Exception as e:
                op.update(status='failed',failed_stage=op['stage'],error=type(e).__name__+': '+str(e));self._save(op)
            return self.public(op)
