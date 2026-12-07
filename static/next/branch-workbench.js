'use strict';
(() => {
 const root=document.getElementById('branch-workbench');if(!root)return;
 const api=BridgeAPI.request,e=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
 root.className='branch-workbench';root.append(e('summary','Step 3 · 从书签创建隔离分支 / 四栏对比'));
 const source=e('select'),mode=e('select'),guidance=e('textarea'),title=e('input'),target=e('input'),workspace=e('input'),result=e('pre'),body=e('section');
 for(const value of ['L1_context_only','L2_workspace_restorable']){const o=e('option',value==='L1_context_only'?'L1 仅上下文（不恢复历史文件）':'L2 精确检查点文件恢复');o.value=value;mode.append(o);}
 guidance.maxLength=2000;guidance.placeholder='新指导（可留空）';title.placeholder='分支标题（可留空）';target.placeholder='隔离目录（可留空；必须位于服务端配置的分支根下）';workspace.placeholder='仅L1：显式选定已有工作区（可留空；不会复制/回滚它）';
 let preview=null;
 const button=(text,fn)=>{const b=e('button',text);b.type='button';b.onclick=async()=>{b.disabled=true;try{await fn();}catch(err){result.textContent=err.message;}finally{b.disabled=false;}};return b;};
 const clear=()=>{preview=null;create.disabled=true;};
 source.onchange=()=>{clear();const hit=JSON.parse(source.value||'null');mode.children[1].disabled=!hit?.l2;mode.value='L1_context_only';if(hit&&!hit.l2)result.textContent='此书签没有可信精确 checkpoint 映射，L2 文件恢复不可用；L1 只交接上下文，不冒充历史磁盘。';};
 for(const x of [mode,guidance,title,target,workspace]){x.oninput=clear;x.onchange=clear;}
 const selection=()=>{const hit=JSON.parse(source.value||'null');if(!hit)throw Error('先选择服务端受信来源中的书签');return {source_id:hit.source_id,anchor_id:hit.anchor_id,mode:mode.value,guidance:guidance.value};};
 const create=button('确认创建 draft / unbound 分支',async()=>{
  if(!preview)throw Error('先预览当前简报');
  if(!await UIForms.confirm({title:'创建独立分支（不会自动启动）',message:'外部副作用未知，不恢复进程/浏览器/外部服务。L1不恢复历史磁盘。',confirmText:'创建未绑定草稿',cancelText:'取消'}))return;
  const request={...selection(),expected_brief_digest:preview.brief_digest,expected_binding_digest:preview.binding_digest,
   ...(title.value?{title:title.value}:{}),...(target.value?{target_dir:target.value}:{}),...(workspace.value?{workspace_dir:workspace.value}:{})};
  const built=await HLBPendingWrites.send(api,'/api/branches/from-anchor',request);
  result.textContent=JSON.stringify(built,null,2)+'\n尚未绑定或启动。请在 dsh 打开工作区，先绑定目标宿主，再显式启动。';
  const link=e('a','打开此分支任务（绑定与启动分开）');link.href='?session='+encodeURIComponent(built.task_id);body.append(link);
  left.value=built.task_id;
 });create.disabled=true;
 const loadSources=async()=>{
  const data=await api('/api/branches/sources');source.replaceChildren();
  for(const s of data.sources)for(const a of s.anchors){const o=e('option',s.source_id+' · '+a.node_id+' · seq '+a.snapshot_seq);o.value=JSON.stringify({source_id:s.source_id,anchor_id:a.anchor_id,l2:a.l2_candidate});source.append(o);}
  source.onchange();if(!source.children.length)result.textContent='尚无可用来源/书签。须由服务端配置持久 reader；浏览器不能登记磁盘或密钥路径。';
 };
 const load=button('读取受信来源与书签',loadSources);
 globalThis.HLBBranchReference=async reference=>{
  if(!reference||Object.keys(reference).some(k=>!['source_id','anchor_id','guidance'].includes(k))||typeof reference.guidance!=='string'||reference.guidance.length>2000)throw Error('分支简报指导上限2000字，请显式精简后再转入；不会截断原指导。');
  await loadSources();
  const option=[...source.children].find(o=>{const v=JSON.parse(o.value);return v.source_id===reference.source_id&&v.anchor_id===reference.anchor_id;});
  if(!option)throw Error('该锚点已不可用，请重新读取受信来源。');
  source.value=option.value;source.onchange();guidance.value=reference.guidance;clear();root.open=true;root.scrollIntoView?.({block:'nearest'});
  result.textContent='已从只读预演填入书签和当前指导；尚未预览、创建、绑定或启动任何分支。请在此独立确认。';
 };
 body.append(e('p','预览 → 创建隔离草稿 → 绑定目标宿主 → 显式启动；每一步独立确认。'),load,source,mode,title,guidance,target,workspace,
  button('预览当前模式六段简报（零写入）',async()=>{const response=await api('/api/branches/preview',selection());preview=response.brief;create.disabled=!preview.budget.start_allowed;result.textContent=preview.preview+'\n内容摘要：'+preview.brief_digest+'\n绑定摘要：'+preview.binding_digest+'\n预算：'+preview.budget.status;}),create,result);
 const left=e('input'),right=e('input'),panels=e('section');left.placeholder='左侧分支 task_id';right.placeholder='右侧分支 task_id';panels.className='branch-compare-grid';
 const card=(heading,value)=>{const c=e('article');c.append(e('h3',heading));return c;};
 const scalar=x=>x===null||x===undefined?'未上报':typeof x==='object'?JSON.stringify(x):String(x);
 const table=(parent,headers,rows)=>{const t=e('table'),head=e('tr');for(const h of headers)head.append(e('th',h));t.append(head);for(const row of rows){const tr=e('tr');for(const value of row)tr.append(e('td',scalar(value)));t.append(tr);}parent.append(t);};
 body.append(e('h2','分支对比（不混画两棵树、不自动排名）'),left,right,button('读取四栏对比',async()=>{
  const data=await api('/api/branches/compare?'+new URLSearchParams({left:left.value,right:right.value}));panels.replaceChildren();
  const a=card('1. 前提与进展完整性');a.append(e('strong',data.premise.label));table(a,['项目','左','右'],Object.keys(data.premise.left).map(k=>[k,data.premise.left[k],data.premise.right[k]]).concat(Object.keys(data.premise.left_completeness).map(k=>[k,data.premise.left_completeness[k],data.premise.right_completeness[k]])));
  const b=card('2. 文件改动与验收项');table(b,['文件','归属','左','右'],data.changes.files.map(x=>[x.path,x.presence,x.left,x.right]));table(b,['验收项','左','右'],data.changes.criteria.map(x=>[x.criterion_id,x.left,x.right]));
  if(!data.changes.criteria.length)b.append(e('small','未设可核验条款；不是“全部通过”。'));
  const c=card('3. 死路与未解报错');table(c,['项目','左','右'],[['死路差集',data.dead_ends_and_errors.ruled_out.left_only,data.dead_ends_and_errors.ruled_out.right_only],['未解差集',data.dead_ends_and_errors.unresolved.left_only,data.dead_ends_and_errors.unresolved.right_only],['原生已观测错误',data.dead_ends_and_errors.left_native_errors,data.dead_ends_and_errors.right_native_errors]]);
  const d=card('4. 工作 Agent / 翻译助手分账');table(d,['账目','左','右'],[['工作 Agent',data.costs.left.work_agent,data.costs.right.work_agent],['翻译助手',data.costs.left.assistant,data.costs.right.assistant]]);
  panels.append(a,b,c,d);
 }),panels);root.append(body);
})();
