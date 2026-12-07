"""Idempotent cold workspace publication. Never starts a model or rewinds a parent."""
import copy
from contextlib import contextmanager
import hashlib
import json
import ntpath
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import stat
import threading
import uuid
from checkpoint_freeze import digest

_mutexes = {}
_guard = threading.Lock()


class BuildFailure(RuntimeError):
    def __init__(self, operation):
        self.operation = operation
        super().__init__('continuation build failed at %s: %s' % (operation['failed_stage'], operation['error']))


def _schema(store):
    store.tasks.db.execute('''CREATE TABLE IF NOT EXISTS continuation_builds(
        id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, target TEXT UNIQUE NOT NULL, data TEXT NOT NULL)''')


def _load(store, key):
    row = store.tasks.db.execute('SELECT data FROM continuation_builds WHERE id=?', (key,)).fetchone()
    if not row: raise KeyError('continuation request not found: ' + key)
    return json.loads(row['data'])


def _save(store, op):
    from store import utc_now
    op['updated_at'] = utc_now()
    with store.tasks.tx():
        store.tasks.db.execute('UPDATE continuation_builds SET data=? WHERE id=?',
                               (json.dumps(op, ensure_ascii=False), op['request_id']))


def _public(op):
    return {k: copy.deepcopy(v) for k, v in op.items() if k not in ('bundle', 'intent')}


def get_build(store, request_id):
    with store.tasks.tx():
        _schema(store)
        return _public(_load(store, request_id))


def _is_link(path):
    return path.is_symlink() or bool(getattr(path.lstat(), 'st_file_attributes', 0) & 0x400)


def _no_links(path):
    for p in [path] + list(path.parents):
        if os.path.lexists(str(p)) and _is_link(p): raise ValueError('linked/reparse path not allowed: ' + str(p))


def _target_path(value, source):
    raw = Path(value).expanduser().absolute()
    _no_links(raw)
    target = raw.resolve()
    if source.anchor.lower() == target.anchor.lower():
        target_key,source_key=os.path.normcase(str(target)),os.path.normcase(str(source))
        common = os.path.commonpath([target_key,source_key])
        if common in (target_key,source_key): raise ValueError('branch root must not overlap parent workspace')
    return target


@contextmanager
def _build_lock(store, request_id):
    lockdir = store.data_dir / 'continuation-locks'
    lockdir.mkdir(exist_ok=True)
    key = str(lockdir / hashlib.sha256(request_id.encode('utf-8')).hexdigest())
    with _guard: mutex = _mutexes.setdefault(key, threading.Lock())
    if not mutex.acquire(False):
        yield False
        return
    fh, acquired = None, False
    try:
        fh = open(key, 'a+b')
        if fh.tell() == 0: fh.write(b'0'); fh.flush()
        fh.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError: pass
        yield acquired
    finally:
        if acquired:
            fh.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        if fh: fh.close()
        mutex.release()


def _inventory(files):
    if not isinstance(files, dict): raise ValueError('invalid file inventory')
    seen = set()
    reserved = {'CON','PRN','AUX','NUL'} | {'COM%d'%n for n in range(1,10)} | {'LPT%d'%n for n in range(1,10)}
    for name, entry in files.items():
        p = PurePosixPath(name)
        if not name or p.is_absolute() or ntpath.splitdrive(name)[0] or '\\' in name or p.as_posix() != name:
            raise ValueError('unsafe snapshot path: ' + name)
        for part in p.parts:
            if part in ('.','..') or part.endswith(('.', ' ')) or any(c in part for c in ':<>"|?*') or any(ord(c)<32 for c in part):
                raise ValueError('unsafe snapshot path: ' + name)
            if part.split('.')[0].upper() in reserved: raise ValueError('reserved snapshot path: ' + name)
            if part.casefold() in ('.git','.hg','.svn'): raise ValueError('repository control pointer is not restorable: '+name)
        key = name.casefold()
        if key in seen: raise ValueError('case-colliding snapshot paths: ' + name)
        seen.add(key)
        if not isinstance(entry, dict) or type(entry.get('size')) is not int or entry['size'] < 0: raise ValueError('invalid file entry')
        sha = entry.get('sha256')
        if not isinstance(sha,str) or len(sha)!=64 or any(c not in '0123456789abcdef' for c in sha): raise ValueError('invalid file digest')
    for key in seen:
        parts = key.split('/')
        if any('/'.join(parts[:n]) in seen for n in range(1,len(parts))): raise ValueError('file/directory collision: '+key)


def _guidance(context, selected, branch_id):
    available = {g['id']: g for g in (context.get('workflow') or {}).get('guidance', [])
                 if g.get('active') and (g.get('scope') != 'once' or not g.get('acknowledged'))}
    if selected is None: selected = [k for k,g in available.items() if g['scope'] != 'once']
    if not isinstance(selected,list) or any(not isinstance(k,str) for k in selected) or len(set(selected))!=len(selected):
        raise ValueError('guidance_ids must be a unique list of strings')
    if any(k not in available for k in selected): raise ValueError('unknown/inactive/consumed guidance selected')
    result=[]
    for key in selected:
        g=copy.deepcopy(available[key])
        g.update(source_guidance_id=key, id='g-'+hashlib.sha256((branch_id+key).encode()).hexdigest()[:12])
        if g['scope']=='once': g['acknowledged']=False
        result.append(g)
    return result


def render_handoff(bundle):
    c,e=bundle['source'],bundle['execution_context']
    lines=['# HANDOFF_CONTINUATION','','这是冷接续：继承文件、计划和选定指导，不等于恢复完整聊天上下文或运行环境。',
           '', '## 来源', '源任务：%s / 检查点：%s / Run：%s / epoch：%s' %
           (c['source_task_id'],c['checkpoint_id'],c['run_id'],c['epoch']),
           '事件截止点：%s；原任务保持不变。'%c['event_cutoff'], '', '## 本次目标',e['objective'],
           '', '## 分叉理由',bundle['reason'] or '沿原方向接续', '', '## 冻结主计划（历史规划，须修订后独立审批）']
    for step in (e.get('workflow') or {}).get('steps',[]):
        lines.append('- %s %s [%s]；验收：%s'%(step['step_id'],step['title'],step['status'],step['done_when']))
    lines+=['','## 选定继承的指导']
    lines+=['- [%s] %s'%(g['scope'],g['text']) for g in bundle['inherited_guidance']] or ['（无）']
    lines+=['','## 本次新指导',bundle['new_guidance'] or '（无）','','## 文件与环境边界',
            '已校验文件：%s；总字节：%s。父环境的测试结果不是本分支复测结果。'%(len(bundle['files']),bundle['workspace_bytes'])]
    for item in bundle['excluded']: lines.append('- 排除 %s：%s'%(item['path'],item['reason']))
    lines+=['- '+item for item in bundle['limitations']]
    lines+=['','## 启动约定','先调用 hl_branch_context 和 hl_progress，只读核对文件及依赖；',
            '提交修订 hl_plan 并等待本分支独立审批，之后才执行写入或命令。',
            '交接包位于工作区外的 handoff/；manifest.json 是唯一机器事实源，本文件由它单向生成。','']
    return '\n'.join(lines)


def _bundle(store, parent, cid, intent, bid, sid, now):
    with store.lock:
        frozen=store.frozen_checkpoint_context(parent,cid)
        if not frozen['standard_continuation_allowed']: raise ValueError('checkpoint_incomplete: '+', '.join(frozen['issues']))
        context=frozen['context']; snapshot=store.get_snapshot_manifest(parent,cid)
    if context.get('source_task_id')!=parent or context.get('checkpoint_id')!=cid or not context.get('workspace_dir'):
        raise ValueError('frozen continuation source identity/workspace is incomplete')
    files=copy.deepcopy(snapshot['files']); _inventory(files)
    selected=_guidance(context,intent['guidance_ids'],bid)
    execution=copy.deepcopy(context)
    execution.update(task_id=sid, run_id=None, epoch=None,
                     source_run_ref=dict(run_id=context.get('run_id'),epoch=context.get('epoch')))
    if execution.get('workflow'):
        execution['workflow'].update(guidance=copy.deepcopy(selected),phase='revising',pending_card=None,
            decisions={},active_step_ids=[],admitted_ops=0,discovered=0,approved_revision=0,review_after_revision=True)
    return dict(schema='continuation-bundle-1',branch_id=bid,task_id=sid,created_at=now,
        source=copy.deepcopy(context),source_freeze_sha256=digest(context),execution_context=execution,
        inherited_guidance=selected,relation_type=intent['relation_type'],reason=intent['reason'],new_guidance=intent['guidance'],
        files=files,workspace_bytes=sum(x['size'] for x in files.values()),excluded=frozen.get('excluded',[]),
        limitations=frozen['limitations'],restore_scope='declared_files_only',native_context_restored=False,environment_verified=False)


def _reserve(store,parent,cid,intent,request_id):
    from store import utc_now
    with store.tasks.tx():
        _schema(store)
        row=store.tasks.db.execute('SELECT fingerprint FROM continuation_builds WHERE id=?',(request_id,)).fetchone()
        fp=digest(intent)
        if row:
            if row['fingerprint']!=fp: raise ValueError('request_id reused with different continuation parameters')
            return _load(store,request_id)
        bid,sid='br-'+uuid.uuid4().hex[:12],'hl-'+uuid.uuid4().hex[:12]; now=utc_now()
        bundle=_bundle(store,parent,cid,intent,bid,sid,now)
        source=Path(bundle['source']['workspace_dir']).resolve()
        base=os.environ.get('HLB_BRANCHES_DIR') or str(source.parent/(source.name+'-humanloop-branches'))
        root=_target_path(intent['target_dir'] or str(Path(base)/bid),source)
        if os.path.lexists(str(root)): raise ValueError('branch root already exists; existing directories are never adopted: '+str(root))
        op=dict(request_id=request_id,fingerprint=fp,intent=intent,bundle=bundle,branch_id=bid,session_id=sid,
            parent_session_id=parent,parent_checkpoint_id=cid,branch_root=str(root),
            staging_root=str(root.parent/('.hlb-staging-'+bid)),workspace_dir=str(root/'workspace'),
            handoff_path=str(root/'handoff'/'HANDOFF_CONTINUATION.md'),manifest_path=str(root/'handoff'/'manifest.json'),
            strategy='copy',status='preparing',stage='reserved',failed_stage=None,error=None,restored_files=0,restore_verified=False,
            estimated_workspace_bytes=bundle['workspace_bytes'],
            manifest_sha256=hashlib.sha256(_handoff_files(bundle)['handoff/manifest.json']).hexdigest(),
            manifest_content_digest=digest(bundle),attempts=0,
            created_at=now,updated_at=now,title=intent['title'] or '%s @ %s'%(bundle['source']['title'],cid),
            next_action='构建并校验独立工作区；尚未启动 dsh 或模型')
        try:
            store.tasks.db.execute('INSERT INTO continuation_builds VALUES (?,?,?,?)',
                (request_id,fp,os.path.normcase(str(root)),json.dumps(op,ensure_ascii=False)))
        except Exception as exc:
            if 'UNIQUE' in str(exc): raise ValueError('target root reserved by another continuation request')
            raise
        return op


def _owner(op): return dict(request_id=op['request_id'],fingerprint=op['fingerprint'],branch_id=op['branch_id'])


def _verify_owner(root,op):
    _no_links(root); marker=root/'.hlb-owner.json'; _no_links(marker)
    if not marker.is_file() or json.loads(marker.read_text(encoding='utf-8'))!=_owner(op):
        raise ValueError('directory is not owned by this continuation operation: '+str(root))


def _restore(store,op,workspace):
    from store import _atomic_write_bytes
    _inventory(op['bundle']['files'])
    for name,entry in op['bundle']['files'].items():
        path=workspace.joinpath(*PurePosixPath(name).parts); _no_links(path)
        data=store.read_blob(entry['sha256'])
        if len(data)!=entry['size'] or hashlib.sha256(data).hexdigest()!=entry['sha256']: raise ValueError('corrupt snapshot blob: '+name)
        if path.is_file() and path.read_bytes()==data: continue
        _atomic_write_bytes(path,data,mode=(int(entry.get('mode',0o644))&0o755)|0o600)


def _handoff_files(bundle):
    return {'handoff/manifest.json':(json.dumps(bundle,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode('utf-8'),
            'handoff/HANDOFF_CONTINUATION.md':render_handoff(bundle).encode('utf-8')}


def _verify(root,op):
    _verify_owner(root,op)
    expected={'workspace/'+p:(v['sha256'],v['size']) for p,v in op['bundle']['files'].items()}
    expected.update({p:(hashlib.sha256(b).hexdigest(),len(b)) for p,b in _handoff_files(op['bundle']).items()})
    allowed_dirs={'workspace','handoff'}
    for name in expected:
        allowed_dirs.update(p.as_posix() for p in PurePosixPath(name).parents if p.as_posix()!='.')
    found=set()
    def walk_error(exc): raise exc
    for directory,dirs,names in os.walk(str(root),followlinks=False,onerror=walk_error):
        for d in dirs:
            directory_path=Path(directory)/d
            if _is_link(directory_path): raise ValueError('linked directory in branch')
            if directory_path.relative_to(root).as_posix() not in allowed_dirs: raise ValueError('unexpected directory in branch')
        for name in names:
            path=Path(directory)/name
            st=path.lstat()
            if _is_link(path) or not stat.S_ISREG(st.st_mode) or st.st_nlink>1: raise ValueError('unsafe/linked branch file')
            rel=path.relative_to(root).as_posix()
            if rel=='.hlb-owner.json': continue
            if rel not in expected: raise ValueError('unexpected file in branch: '+rel)
            data=path.read_bytes()
            if (hashlib.sha256(data).hexdigest(),len(data))!=expected[rel]: raise ValueError('restored file hash mismatch: '+rel)
            found.add(rel)
    if found!=set(expected): raise ValueError('restored file inventory is incomplete')


def _publish(staging,root):
    # No-replace is required: plain POSIX rename can replace an empty user dir.
    if os.name=='nt': os.rename(str(staging),str(root))
    else:
        import ctypes
        libc=ctypes.CDLL(None,use_errno=True); rename=getattr(libc,'renameat2',None)
        if rename is None: raise RuntimeError('atomic no-replace directory publication unavailable')
        if rename(-100,os.fsencode(staging),-100,os.fsencode(root),1)!=0: raise OSError(ctypes.get_errno(),'no-replace publication failed')


def _build_files(store,op):
    from store import atomic_write_json,_atomic_write_bytes
    root,staging=Path(op['branch_root']),Path(op['staging_root'])
    _no_links(root); _no_links(staging); root.parent.mkdir(parents=True,exist_ok=True)
    if root.exists():
        _verify(root,op)
        return
    if staging.exists(): _verify_owner(staging,op)
    else:
        bootstrap=staging.parent/('.hlb-bootstrap-'+op['branch_id']+'-'+uuid.uuid4().hex[:12])
        bootstrap.mkdir()
        atomic_write_json(bootstrap/'.hlb-owner.json',_owner(op))
        _verify_owner(bootstrap,op)
        _publish(bootstrap,staging)
    for sub in ('workspace','handoff'):
        path=staging/sub; _no_links(path); path.mkdir(exist_ok=True)
    # A killed atomic writer may leave its named temp file. Only remove temp
    # files for known destinations inside our owned staging tree, never source.
    expected={'workspace/'+name for name in op['bundle']['files']} | set(_handoff_files(op['bundle']))
    for name in expected:
        dest=staging.joinpath(*PurePosixPath(name).parts); _no_links(dest.parent)
        if not dest.parent.is_dir(): continue
        for candidate in dest.parent.glob('.'+dest.name+'.*.tmp'):
            if candidate.relative_to(staging).as_posix() in expected: continue
            if not re.fullmatch(re.escape('.'+dest.name)+r'\.[0-9a-f]{32}\.tmp',candidate.name): continue
            _no_links(candidate)
            if not stat.S_ISREG(candidate.lstat().st_mode) or candidate.lstat().st_nlink!=1: raise ValueError('unsafe orphan atomic temp file')
            candidate.resolve().relative_to(staging.resolve())
            candidate.unlink()
    needed=op['estimated_workspace_bytes']+sum(len(x) for x in _handoff_files(op['bundle']).values())+1024*1024
    if shutil.disk_usage(str(root.parent)).free<needed: raise OSError('insufficient disk space for branch construction')
    op['stage']='restoring'; _save(store,op); _restore(store,op,staging/'workspace')
    op['stage']='handoff'; _save(store,op)
    for name,data in _handoff_files(op['bundle']).items():
        dest=staging.joinpath(*PurePosixPath(name).parts); _no_links(dest); _atomic_write_bytes(dest,data)
    op['stage']='verifying'; _save(store,op); _verify(staging,op)
    op['stage']='publishing'; _save(store,op)
    if root.exists(): raise ValueError('branch target appeared during construction')
    _no_links(root.parent); _verify_owner(staging,op)
    _publish(staging,root); _verify(root,op)


def _register_child(store,op):
    b,sid=op['bundle'],op['session_id']
    with store.tasks.tx():
        if store._meta_path(sid).is_file():
            meta=store.get_session(sid)
            if meta.get('parent_session_id')!=op['parent_session_id'] or meta.get('workspace_dir')!=op['workspace_dir']:
                raise ValueError('child identity collision')
        else:
            meta=store.create_session(session_id=sid,workspace_dir=op['workspace_dir'],title=op['title'],
                parent_session_id=op['parent_session_id'],parent_checkpoint_id=op['parent_checkpoint_id'],
                branch_guidance=b['new_guidance'],_construction_request_id=op['request_id'])
        meta.update(continuation_request_id=op['request_id'],continuation_manifest_path=op['manifest_path'],
                    continuation_manifest_sha256=op['manifest_sha256'],relation_type=b['relation_type'],branch_reason=b['reason'])
        store._save_meta_locked(meta)
        if not store.tasks.row('tasks',sid):
            context=copy.deepcopy(b['execution_context'])
            store.planning.fork(sid,{'continuation_freeze':context})
            meta=store.get_session(sid)
            if meta.get('workflow'):
                for g in meta['workflow']['guidance']:
                    if g.get('source_guidance_id') and g['scope']=='once': g['active']=True
                store._save_meta_locked(meta)
            store.tasks.adopt_branch(sid,op['parent_session_id'],op['parent_checkpoint_id'],frozen_context=context)
        op.update(status='waiting_host',stage='registered',restored_files=len(b['files']),restore_verified=True,
                  failed_stage=None,error=None,next_action='在 dsh 打开 workspace 目录并新建会话；之后绑定，模型尚未启动')
        _save(store,op)


def _events(store,op):
    for sid,kind in [(op['parent_session_id'],'branch_created'),(op['session_id'],'branch_initialized')]:
        with store.tasks.tx():
            if not any(e['type']==kind and e['payload'].get('request_id')==op['request_id'] for e in store.read_events(sid)):
                store.append_event(sid,kind,dict(request_id=op['request_id'],branch_id=op['branch_id'],
                    child_session_id=op['session_id'],parent_session_id=op['parent_session_id'],checkpoint_id=op['parent_checkpoint_id'],
                    workspace_dir=op['workspace_dir'],restored_files=op['restored_files'],strategy='copy'))


def create_branch(store,parent_sid,checkpoint_id,*,guidance='',title=None,target_dir=None,strategy='copy',
                  request_id=None,guidance_ids=None,relation_type='continuation',reason=''):
    if strategy!='copy': raise ValueError('git_worktree is disabled: only verified copy continuation is supported')
    if relation_type not in ('continuation','alternative'): raise ValueError('invalid relation_type')
    for name,value,limit in [('guidance',guidance,8000),('reason',reason,8000),('title',title if title is not None else '',200)]:
        if not isinstance(value,str) or len(value)>limit: raise ValueError('invalid '+name)
    if target_dir is not None and (not isinstance(target_dir,str) or not target_dir.strip()): raise ValueError('invalid target_dir')
    request_id=request_id if request_id is not None else 'legacy-'+uuid.uuid4().hex
    if not isinstance(request_id,str) or not 1<=len(request_id)<=160: raise ValueError('request_id required (1..160 characters)')
    intent=dict(parent=parent_sid,checkpoint=checkpoint_id,guidance=guidance,title=title,target_dir=target_dir,
                guidance_ids=guidance_ids,relation_type=relation_type,reason=reason)
    op=_reserve(store,parent_sid,checkpoint_id,intent,request_id)
    with _build_lock(store,request_id) as acquired:
        if not acquired: return get_build(store,request_id)
        with store.tasks.tx(): op=_load(store,request_id)
        if op['status']=='waiting_host':
            _events(store,op)
            return _public(op)
        op.update(status='preparing',stage='preflight',failed_stage=None,error=None,attempts=op['attempts']+1); _save(store,op)
        try:
            _build_files(store,op)
            op['stage']='registering'; _save(store,op); _register_child(store,op)
        except Exception as exc:
            op.update(status='failed',failed_stage=op['stage'],error='%s: %s'%(type(exc).__name__,exc),
                      next_action='修复该阶段问题后，用相同 request_id 重试；不会新建另一个分支')
            _save(store,op)
            raise BuildFailure(_public(op)) from exc
        _events(store,op)
        return _public(op)


def read_branch_handoff(store,sid):
    meta=store.get_session(sid)
    if not meta.get('continuation_request_id'): return None
    with store.tasks.tx():
        _schema(store); op=_load(store,meta['continuation_request_id'])
    if op['session_id']!=sid or op['status']!='waiting_host': raise ValueError('branch handoff is not ready')
    root=Path(op['branch_root']); _verify_owner(root,op)
    for name,data in _handoff_files(op['bundle']).items():
        path=root.joinpath(*PurePosixPath(name).parts); _no_links(path)
        if path.read_bytes()!=data: raise ValueError('handoff file was modified: '+name)
    b=op['bundle']
    # Do not hand unselected historical guidance to the execution agent as rules.
    return dict(manifest_path=op['manifest_path'],manifest_sha256=op['manifest_sha256'],
                execution_context=b['execution_context'],inherited_guidance=b['inherited_guidance'],
                new_guidance=b['new_guidance'],reason=b['reason'],relation_type=b['relation_type'],
                excluded=b['excluded'],limitations=b['limitations'],files=b['files'],
                native_context_restored=False,environment_verified=False)
