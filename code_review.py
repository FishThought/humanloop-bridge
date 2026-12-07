"""Version-bound architecture attachments and evidence-first, read-only code review."""
import ast
import copy
import difflib
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import time
import uuid
from contracts import ContractError, digest, safe_path, wire


PRIORITIES=('must_review','suggested_review','foldable')
PURPOSES=('diff_review','delivery_review')


def text_file(data):
    if len(data)>65536 or b'\0' in data:raise ValueError('binary_or_over_64KiB')
    result=data.decode('utf-8-sig')
    if len(result.splitlines())>2000:raise ValueError('over_2000_lines')
    return result


def make_hunks(path,old,new,old_sha,new_sha):
    before=old.splitlines();after=new.splitlines();result=[]
    for group in difflib.SequenceMatcher(None,before,after,autojunk=False).get_grouped_opcodes(3):
        a,b=group[0][1],group[-1][2];c,d=group[0][3],group[-1][4]
        lines=[]
        for tag,i,j,k,l in group:
            if tag=='equal':
                lines.extend(dict(op=' ',old=x+1,new=k+x-i+1,text=before[x]) for x in range(i,j))
            else:
                lines.extend(dict(op='-',old=x+1,new=None,text=before[x]) for x in range(i,j))
                lines.extend(dict(op='+',old=None,new=x+1,text=after[x]) for x in range(k,l))
        priority='foldable' if path.startswith(('tests/','test/','docs/')) or path.endswith(('.md','.txt')) else 'suggested_review' if path.endswith(('.json','.yml','.yaml','.css','.d.ts')) else 'must_review'
        canonical=path.replace('\\','/').lower();name=canonical.rsplit('/',1)[-1]
        deleted_assertion=canonical.startswith(('tests/','test/')) and any(x['op']=='-' and re.search(r'\bassert\b|\b(?:self\.)?assert[A-Z]\w*\s*\(',x['text']) for x in lines)
        sensitive_config=(name in ('package.json','package-lock.json','npm-shrinkwrap.json','yarn.lock','pnpm-lock.yaml','pyproject.toml','poetry.lock','pipfile','pipfile.lock','setup.py','setup.cfg','uv.lock','cargo.toml','cargo.lock','go.mod','go.sum','composer.json','composer.lock','gemfile','gemfile.lock','.npmrc','dockerfile')
                          or re.fullmatch(r'requirements(?:[-_.][\w.-]+)?\.txt',name) is not None
                          or re.search(r'(?:^|[/_.-])(?:permissions?|privileges?|rbac|acl|iam|security)(?:$|[/_.-])',canonical) is not None)
        if deleted_assertion or sensitive_config:priority='must_review'
        h=dict(path=path,old_start=a+1,old_count=b-a,new_start=c+1,new_count=d-c,old_sha256=old_sha,new_sha256=new_sha,lines=lines)
        h['hunk_id']='H'+digest(h)[:24]
        h.update(priority=priority,classification_basis='sensitive_change_heuristic_not_semantic_proof' if deleted_assertion or sensitive_config else 'path_heuristic_not_semantic_proof',intent_evidence_refs=[],
                 classification_uncertainty='tests_and_glue_can_still_contain_critical_changes')
        result.append(h)
    return result


def local_patrol(path,text,hunks):
    """Only new changed lines; findings are review candidates, never exploit proof."""
    if not path.endswith('.py'):return [],'not_analyzed_language'
    try:tree=ast.parse(text)
    except SyntaxError:return [],'parse_error_not_reviewed'
    parents={child:node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    changed={x['new']:h for h in hunks for x in h['lines'] if x['op']=='+'}
    result=[]
    def add(node,kind,why):
        line=getattr(node,'lineno',0)
        if line not in changed or len(result)>=10:return
        result.append(dict(hunk_id=changed[line]['hunk_id'],path=path,line=line,side='new',kind=kind,
                           observation=why,status='review_candidate_not_confirmed_bug',authority='local_syntax_heuristic',
                           uncertainty='caller_wrappers_locks_or_ownership_may_exist_outside_selected_scope'))
    for node in ast.walk(tree):
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
            for default in node.args.defaults+node.args.kw_defaults:
                if isinstance(default,(ast.List,ast.Dict,ast.Set)):add(default,'shared_mutable_default','默认可变对象可能跨调用共享，核对是否为有意状态。')
        if isinstance(node,ast.Call):
            f=node.func
            if isinstance(f,ast.Attribute) and isinstance(f.value,ast.Name) and f.value.id in ('requests','httpx') and f.attr in ('get','post','put','delete','patch','request'):
                if not any(k.arg in ('timeout',None) for k in node.keywords):add(node,'timeout_not_visible','新增调用处未见显式timeout；需确认封装或客户端是否另有默认超时。')
            if isinstance(f,ast.Name) and f.id=='open':
                p=node;managed=False
                while p in parents:
                    p=parents[p]
                    if isinstance(p,(ast.With,ast.AsyncWith)):managed=True;break
                    if isinstance(p,(ast.FunctionDef,ast.AsyncFunctionDef)):break
                if not managed and not isinstance(parents.get(node),ast.Return):add(node,'resource_ownership_review','新增open不在可见with内；核对关闭责任或资源所有权是否已转移。')
        if isinstance(node,ast.ExceptHandler) and node.type is None and all(isinstance(x,ast.Pass) for x in node.body):
            add(node,'silent_exception_candidate','新增裸except吞掉异常，需核对失败回执与恢复路径。')
    return result,'bounded_python_syntax_not_semantic_or_concurrency_proof'


class CodeReviews:
    TTL=120
    def __init__(self,runtime):
        self.rt=runtime
        runtime.db.executescript('''
        CREATE TABLE IF NOT EXISTS architecture_cards(task TEXT,run TEXT,epoch INTEGER,plan INTEGER,revision INTEGER,data TEXT NOT NULL,
          PRIMARY KEY(task,run,epoch,plan,revision));
        CREATE TABLE IF NOT EXISTS code_review_contexts(id TEXT PRIMARY KEY,task TEXT,purpose TEXT,fingerprint TEXT,data TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS code_review_fingerprint ON code_review_contexts(task,purpose,fingerprint);
        ''')

    def architecture(self,tid):
        rt=self.rt
        with rt.store.lock:
            t=rt.task(tid);h=rt.data('hosts',t['host_key']);w=rt.store.planning.get(tid)
            rows=rt.db.execute('SELECT data FROM architecture_cards WHERE task=? AND run=? AND epoch=? AND plan=? ORDER BY revision DESC LIMIT 1',
                               (tid,h.get('active_run_id'),h['activation_epoch'],w['revision'])).fetchall()
            return dict(current=json.loads(rows[0]['data']) if rows else None,plan_revision=w['revision'],optional=True,affects_plan_approval=False)

    def save_architecture(self,tid,body,origin='operator_declared_not_verified'):
        fields={'request_id','run_id','epoch','binding_revision','recorded_only','plan_revision','expected_attachment_revision','lines'}
        if not isinstance(body,dict) or set(body)-fields:raise ContractError('architecture.unknown_fields')
        if origin not in ('operator_declared_not_verified','model_self_report_not_verified'):raise ContractError('architecture.invalid_origin')
        rt=self.rt;request=body.get('request_id');intent=dict(task=tid,body=body,origin=origin)
        if not isinstance(request,str) or not 1<=len(request)<=128:raise ContractError('request_id_required')
        with rt.tx():
            prior=rt.replay('architecture:'+request,intent)
            if prior:
                _,_,r=rt.controls.active(tid)
                if (body.get('run_id'),body.get('epoch'))!=(r['run_id'],r['epoch']):raise ContractError('architecture.stale_run',409)
                return prior
            _,_,r=rt.controls.fence(tid,body);current=self.architecture(tid)
            if body.get('plan_revision')!=current['plan_revision'] or not current['plan_revision']:raise ContractError('architecture.stale_plan',409)
            revision=(current['current'] or {}).get('attachment_revision',0)
            if type(body.get('expected_attachment_revision')) is not int or body['expected_attachment_revision']!=revision:raise ContractError('architecture.attachment_conflict',409)
            lines=body.get('lines')
            if not isinstance(lines,dict) or set(lines)!={'state','reuse','failure'}:raise ContractError('architecture.three_lines_required')
            for line in lines.values():
                if not isinstance(line,dict) or set(line)!={'applicability','text'} or line['applicability'] not in ('applicable','not_applicable') or not isinstance(line['text'],str) or not 1<=len(line['text'].strip())<=1200:raise ContractError('architecture.reason_required')
            card=dict(schema_revision=1,task_id=tid,run_id=r['run_id'],epoch=r['epoch'],plan_revision=current['plan_revision'],
                      attachment_revision=revision+1,lines=copy.deepcopy(lines),origin=origin,optional=True)
            card['content_hash']=digest(card)
            rt.db.execute('INSERT INTO architecture_cards VALUES (?,?,?,?,?,?)',(tid,r['run_id'],r['epoch'],current['plan_revision'],revision+1,wire(card)))
            result=dict(card=card,changes_plan_approval=False,creates_delivery=False)
            rt.remember('architecture:'+request,intent,result)
            return result

    def baseline(self,tid):
        rt=self.rt
        with rt.store.lock:
            t,h,r=rt.controls.active(tid)
            expected=(rt.store._snapshots_dir(tid)/r['run_id']/'manifest.json').absolute()
            reference=r.get('snapshot_ref');expected_hash=t.get('baseline',{}).get('digest')
        if not reference:return dict(available=False,reason='run_baseline_not_recorded',files={},digest=None)
        from continuation_build import _no_links
        _no_links(expected)
        if Path(reference).absolute()!=expected:raise ContractError('review.baseline_reference_invalid',409)
        try:
            if expected.stat().st_size>4*1024*1024:raise ValueError()
            value=json.loads(expected.read_text(encoding='utf-8'))
            files=value['files']
            from task_runtime import encode
            if not isinstance(files,dict) or hashlib.sha256(encode(files).encode()).hexdigest()!=expected_hash:raise ValueError()
            for name,entry in files.items():
                if not isinstance(name,str) or Path(name).is_absolute() or '..' in Path(name.replace('\\','/')).parts or ':' in name or not isinstance(entry,dict):raise ValueError()
            return dict(available=value.get('available') is True,files=files,digest=digest(files),quality=value.get('quality',{}),authority='captured_run_start_not_git_HEAD')
        except (OSError,ValueError,KeyError,TypeError):raise ContractError('review.baseline_integrity_unavailable',409)

    def catalog(self,tid):
        binding=self.rt.decisions.binding(tid);baseline=self.baseline(tid)
        workspace=self.rt.decisions.workspace(binding['workspace_dir'])
        current={e['path'] for e in workspace['entries'] if e['kind']=='file'}
        all_paths=sorted(current|set(baseline['files']))
        return dict(paths=all_paths[:512],omitted_paths=max(0,len(all_paths)-512),max_selection=8,
                    baseline_available=baseline['available'],baseline_authority=baseline.get('authority'),workspace_scope=workspace['scope'])

    def read_current(self,root,path):
        actual=safe_path(root,path)
        try:
            st=os.lstat(actual)
        except FileNotFoundError:return dict(kind='missing',sha256=None,data=b'')
        if not stat.S_ISREG(st.st_mode) or st.st_size>65536:return dict(kind='unavailable',sha256=None,reason='not_regular_or_over_64KiB')
        flags=os.O_RDONLY|getattr(os,'O_BINARY',0)|getattr(os,'O_NOFOLLOW',0)
        with os.fdopen(os.open(actual,flags),'rb') as stream:
            opened=os.fstat(stream.fileno());data=stream.read(65537)
        after=os.lstat(actual)
        if (st.st_dev,st.st_ino)!=(opened.st_dev,opened.st_ino) or (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns) or len(data)!=st.st_size:raise ContractError('review.file_changed_during_read',409)
        return dict(kind='file',sha256=hashlib.sha256(data).hexdigest(),data=data)

    def blob(self,sha):
        from continuation_build import _no_links
        p=self.rt.store._blob_path(sha);_no_links(p)
        if p.stat().st_size>65536:raise ValueError('baseline_over_64KiB')
        data=self.rt.store.read_blob(sha)
        if hashlib.sha256(data).hexdigest()!=sha:raise ValueError('baseline_blob_hash_mismatch')
        return data

    def build_diff(self,tid,root,baseline,paths):
        hunks=[];files=[];patrol=[];versions={}
        for path in paths:
            current=self.read_current(root,path);versions[path]={k:v for k,v in current.items() if k!='data'}
            entry=baseline['files'].get(path);old_sha=(entry or {}).get('sha256');new_sha=current.get('sha256')
            if current['kind']=='unavailable':files.append(dict(path=path,status='unavailable',reason=current['reason']));continue
            if not baseline['available'] or not entry and baseline.get('quality',{}).get('declared_scope_complete') is not True:
                files.append(dict(path=path,status='baseline_unknown_no_synthetic_diff'));continue
            if old_sha==new_sha:files.append(dict(path=path,status='unchanged'));continue
            try:
                old=text_file(self.blob(old_sha)) if entry else ''
                new=text_file(current['data']) if current['kind']=='file' else ''
            except (OSError,ValueError,UnicodeError):
                files.append(dict(path=path,status='binary_or_baseline_unavailable_not_reviewed'));continue
            rows=make_hunks(path,old,new,old_sha,new_sha)
            remaining=64-len(hunks);visible=rows[:remaining]
            local,coverage=local_patrol(path,new,visible);patrol.extend(local)
            hunks.extend(visible)
            files.append(dict(path=path,status='changed_observed',old_sha256=old_sha,new_sha256=new_sha,
                              omitted_hunks=max(0,len(rows)-remaining),static_coverage=coverage))
        # Direct path association, not a fabricated causal intent edge.
        with self.rt.store.lock:
            calls=self.rt.db.execute('SELECT id,data FROM calls WHERE task=? ORDER BY rowid DESC LIMIT 100',(tid,)).fetchall()
        for hunk in hunks:
            for row in calls:
                data=json.loads(row['data'])
                for p in data.get('tool_input',{}).values():
                    try:
                        if safe_path(root,p)==safe_path(root,hunk['path']):hunk['intent_evidence_refs'].append('call:'+row['id']);break
                    except (ValueError,TypeError):pass
            hunk['intent_evidence_refs']=hunk['intent_evidence_refs'][:8]
            hunk['intent_basis']='observed_path_association_not_semantic_inference'
        return dict(hunks=hunks,files=files,local_findings=patrol[:16],authority='versioned_diff_and_heuristic_navigation_not_acceptance'),versions

    def prepare(self,tid,body):
        fields={'request_id','run_id','epoch','binding_revision','recorded_only','purpose','paths','hunk_ids'}
        if not isinstance(body,dict) or set(body)-fields or body.get('purpose') not in PURPOSES:raise ContractError('review.invalid_fields_or_purpose')
        rt=self.rt;request=body.get('request_id');intent=dict(task=tid,body=body)
        if not isinstance(request,str) or not 1<=len(request)<=128:raise ContractError('request_id_required')
        with rt.tx():
            prior=rt.replay('review:'+request,intent)
            if prior:self.assert_current(tid,prior['context']['context_id'],False);return prior
            rt.controls.fence(tid,body);binding=rt.decisions.binding(tid)
            architecture=self.architecture(tid)['current'];contract=rt.contracts.current(tid)
        baseline=self.baseline(tid);workspace=rt.decisions.workspace(binding['workspace_dir'])
        known={x['path'] for x in workspace['entries'] if x['kind']=='file'}|set(baseline['files'])
        default=[p for p,e in workspace['artifact_versions'].items() if (baseline['files'].get(p) or {}).get('sha256')!=e['sha256']]
        paths=body.get('paths',default[:8])
        if not isinstance(paths,list) or len(paths)>8 or any(not isinstance(p,str) or p not in known for p in paths) or len(paths)!=len(set(paths)):raise ContractError('review.paths_not_in_trusted_catalog')
        report,versions=self.build_diff(tid,binding['workspace_dir'],baseline,paths)
        from delivery_matrix import project_delivery
        matrix=project_delivery(rt,tid)
        selected_ids=body.get('hunk_ids',[h['hunk_id'] for h in report['hunks'][:6]])
        known_hunks={h['hunk_id']:h for h in report['hunks']}
        if not isinstance(selected_ids,list) or len(selected_ids)>6 or any(not isinstance(x,str) or x not in known_hunks for x in selected_ids) or len(selected_ids)!=len(set(selected_ids)):raise ContractError('review.invalid_hunk_selection')
        model_hunks=[]
        for ident in selected_ids:
            hunk=known_hunks[ident]
            limited=copy.deepcopy(hunk)
            limited['lines']=hunk['lines'][:40];limited['omitted_lines']=max(0,len(hunk['lines'])-40)
            model_hunks.append(limited)
        refs=[h['hunk_id'] for h in model_hunks]
        refs+=list(dict.fromkeys(r for h in model_hunks for r in h['intent_evidence_refs']))
        refs+=list(dict.fromkeys(r for c in matrix['criteria'] for r in c['receipt_refs']))
        refs+=list(dict.fromkeys(x['source_ref'] for x in matrix['claims']))
        matrix_view=copy.deepcopy(matrix);matrix_view['observations']=matrix_view['observations'][:12]
        matrix_view['claims']=matrix_view['claims'][:12]
        material=dict(schema_revision=1,review_kind='advisory_review',purpose=body['purpose'],identity={k:v for k,v in binding.items() if k!='workspace_dir'},
                      contract=contract,architecture_card=architecture,matrix=matrix_view,
                      diff=dict(hunks=model_hunks,files=report['files'],local_findings=report['local_findings'],omitted_model_hunks=len(report['hunks'])-len(model_hunks)),
                      evidence_refs=sorted(set(refs)),criteria_ids=[c['criterion_id'] for c in matrix['criteria']],
                      claim_ids=list(dict.fromkeys(c['source_ref'] for c in matrix_view['claims'])),
                      limitations=['not_a_semantic_or_concurrency_proof','not_an_acceptance_override','bounded_hunks_files_and_language_coverage'])
        exported=rt.assistant.redact(material)
        public_report=rt.assistant.redact(report)
        if len(wire(exported).encode())>31000:raise ContractError('review.model_input_budget_exceeded',413)
        fingerprint=digest(dict(material=material,versions=versions,workspace=workspace['fingerprint'],baseline=baseline['digest']))
        with rt.tx():
            rt.controls.fence(tid,body)
            if rt.decisions.binding(tid)!=binding or self.architecture(tid)['current']!=architecture:raise ContractError('review.changed_during_capture',409)
            prior=rt.replay('review:'+request,intent)
            if prior:return prior
            row=rt.db.execute('SELECT data FROM code_review_contexts WHERE task=? AND purpose=? AND fingerprint=? ORDER BY rowid DESC LIMIT 1',(tid,body['purpose'],fingerprint)).fetchone()
            value=json.loads(row['data']) if row else None
            if value is None or value['expires_at']<=time.time():
                now=time.time();cid=digest(dict(fingerprint=fingerprint,nonce=uuid.uuid4().hex));exported['context_id']=cid
                value=dict(schema_revision=1,context_id=cid,task_id=tid,purpose=body['purpose'],created_at=now,expires_at=now+self.TTL,
                           binding=binding,architecture_hash=digest(architecture),baseline_digest=baseline['digest'],workspace_fingerprint=workspace['fingerprint'],
                           paths=paths,current_versions=versions,model_input=exported,report=public_report)
                value['content_hash']=digest(value)
                rt.db.execute('INSERT INTO code_review_contexts VALUES (?,?,?,?,?)',(cid,tid,body['purpose'],fingerprint,wire(value)))
            result=dict(context=self.public(value),model_calls=0,changes_plan_approval=False,creates_delivery=False)
            rt.remember('review:'+request,intent,result)
            return result

    def load(self,tid,cid):
        with self.rt.store.lock:
            row=self.rt.db.execute('SELECT data FROM code_review_contexts WHERE id=? AND task=?',(cid,tid)).fetchone()
        if not row:raise ContractError('review.context_unknown',404)
        value=json.loads(row['data']);check=copy.deepcopy(value);claimed=check.pop('content_hash',None)
        if digest(check)!=claimed:raise ContractError('review.context_integrity_error',409)
        return value

    @staticmethod
    def public(value):
        return {k:v for k,v in value.items() if k not in ('binding','current_versions','workspace_fingerprint','architecture_hash','baseline_digest')}

    def assert_current(self,tid,cid,check_workspace=True):
        value=self.load(tid,cid)
        if value['expires_at']<=time.time():raise ContractError('review.expired',409)
        if self.rt.decisions.binding(tid)!=value['binding'] or digest(self.architecture(tid)['current'])!=value['architecture_hash']:raise ContractError('review.run_plan_contract_or_attachment_changed',409)
        if check_workspace:
            if self.baseline(tid)['digest']!=value['baseline_digest']:raise ContractError('review.baseline_changed',409)
            if self.rt.decisions.workspace(value['binding']['workspace_dir'])['fingerprint']!=value['workspace_fingerprint']:raise ContractError('review.workspace_changed',409)
            for p,expected in value['current_versions'].items():
                observed=self.read_current(value['binding']['workspace_dir'],p)
                if {k:v for k,v in observed.items() if k!='data'}!=expected:raise ContractError('review.file_version_changed',409)
        return value

    def status(self,tid,cid):
        try:
            value=self.assert_current(tid,cid)
            return dict(current=True,expires_at=value['expires_at'],reason=None)
        except (ValueError,KeyError,OSError) as e:return dict(current=False,reason=str(e) if isinstance(e,ContractError) else 'review.source_unavailable')

    def validate_output(self,j,output):
        base={'context_id','review_kind','summary','findings','limitations'}
        fields=base|({'navigation','reviewed_hunk_ids'} if j['purpose']=='diff_review' else set())
        if not isinstance(output,dict) or set(output)!=fields or output['context_id']!=j['context_id'] or output['review_kind']!='advisory_review':raise ContractError('review.output.fields_or_binding')
        if not isinstance(output['summary'],str) or not 1<=len(output['summary'])<=1200 or not isinstance(output['limitations'],list) or len(output['limitations'])>8 or any(not isinstance(x,str) or len(x)>500 for x in output['limitations']):raise ContractError('review.output.summary_or_limits')
        findings=output['findings'];refs=j['input']['evidence_refs'];hunks={h['hunk_id']:h for h in j['input']['diff']['hunks']}
        if not isinstance(findings,list) or len(findings)>6:raise ContractError('review.output.findings_limit')
        for f in findings:
            needed={'hunk_id','side','line','kind','observation','hypothesis','recommendation','evidence_refs'} if j['purpose']=='diff_review' else {'subject_kind','subject_id','assessment','explanation','evidence_refs'}
            if not isinstance(f,dict) or set(f)!=needed:raise ContractError('review.output.finding_fields')
            if not isinstance(f['evidence_refs'],list) or len(f['evidence_refs'])>8 or any(x not in refs for x in f['evidence_refs']):raise ContractError('review.output.invalid_refs')
            if j['purpose']=='diff_review':
                h=hunks.get(f['hunk_id'])
                if not h or f['side'] not in ('old','new') or type(f['line']) is not int or f['line'] not in [x[f['side']] for x in h['lines'] if x['op'] in ('+','-') and x[f['side']] is not None]:raise ContractError('review.output.invalid_hunk_or_line')
                if f['kind'] not in ('concurrency','timeout','resource_lifetime','idempotence','reuse','complexity','other'):raise ContractError('review.output.kind_invalid')
                if any(not isinstance(f[k],str) or not 1<=len(f[k])<=1200 for k in ('observation','hypothesis','recommendation')):raise ContractError('review.output.text_invalid')
            else:
                ids=j['input']['criteria_ids'] if f['subject_kind']=='criterion' else j['input']['claim_ids'] if f['subject_kind']=='claim' else []
                if f['subject_id'] not in ids or f['assessment'] not in ('needs_evidence','possible_gap','possible_conflict') or not isinstance(f['explanation'],str) or not 1<=len(f['explanation'])<=1200:raise ContractError('review.output.invalid_subject_or_assessment')
        result=copy.deepcopy(output)
        if j['purpose']=='diff_review':
            nav=output['navigation'];reviewed=output['reviewed_hunk_ids']
            if not isinstance(reviewed,list) or len(reviewed)!=len(set(reviewed)) or any(x not in hunks for x in reviewed):raise ContractError('review.output.invalid_reviewed_hunks')
            if not isinstance(nav,list) or len(nav)>6 or any(not isinstance(n,dict) or set(n)!={'hunk_id','priority','reason'} or n['hunk_id'] not in hunks or n['priority'] not in PRIORITIES or not isinstance(n['reason'],str) or not 1<=len(n['reason'])<=1000 for n in nav):raise ContractError('review.output.invalid_navigation')
            if any(f['hunk_id'] not in reviewed for f in findings):raise ContractError('review.output.finding_not_reviewed')
            result['unreviewed_hunk_ids']=[h for h in hunks if h not in reviewed]
            result['omitted_model_hunks']=j['input']['diff']['omitted_model_hunks']
            for f in result['findings']:f['path']=hunks[f['hunk_id']]['path']
        result.update(authority='advisory_review_not_acceptance',changes_verification=False,creates_delivery=False,
                      verification_status_source='deterministic_matrix_only')
        return result
