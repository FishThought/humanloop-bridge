'use strict';
globalThis.CodeReviewWorkbench={
 mount(api,tid){
  const e=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
  const root=e('details');root.className='code-review-workbench';root.append(e('summary','程序员白盒审阅 · 可选架构附件 / Diff 导览'));
  const status=e('p','只读审阅不接受交付、不改验收颜色；模型调用需单独确认。'),error=e('p'),architecture=e('section'),files=e('section'),report=e('section'),advice=e('section'),billing=e('pre'),purpose=e('select');
  files.className='review-file-picker';
  for(const [value,label] of [['diff_review','Diff高信号体检'],['delivery_review','交付语义审阅（不改本地矩阵）']]){const o=e('option',label);o.value=value;purpose.append(o);}purpose.value='diff_review';
  let cardState=null,context=null,jobId=null,revision=0,timer=null,pickers=[],hunkPickers=[],hunkSelectionDirty=false;
  const fields={};
  for(const [key,label] of [['state','状态放哪'],['reuse','复用哪些已有模块'],['failure','并发与失败如何处理']]){
   const applicable=e('select');for(const value of ['applicable','not_applicable']){const o=e('option',value==='applicable'?'适用':'不适用（必须说明原因）');o.value=value;applicable.append(o);}applicable.value='applicable';
   const text=e('textarea');text.rows=2;text.maxLength=1200;text.placeholder=label+'；不适用时填写理由';fields[key]={applicable,text};architecture.append(e('h4',label),applicable,text);
  }
  const button=(label,fn)=>{const b=e('button',label);b.type='button';b.onclick=async()=>{b.disabled=true;try{await fn();error.textContent='';}catch(err){error.textContent=err.message;}finally{b.disabled=false;}};return b;};
  const invalidate=()=>{revision++;context=null;report.replaceChildren();advice.replaceChildren();if(timer)clearTimeout(timer);status.textContent='输入/附件选择已变，请重新准备版本绑定的只读材料。';};purpose.onchange=invalidate;
  async function send(path,body){const c=await api('/api/tasks/'+tid+'/control');return HLBPendingWrites.send(api,'/api/tasks/'+tid+'/'+path,{run_id:c.run_id,epoch:c.epoch,binding_revision:c.binding_revision,...body});}
  async function load(){
   const [a,catalog]=await Promise.all([api('/api/tasks/'+tid+'/architecture-cards'),api('/api/tasks/'+tid+'/code-review/catalog')]);cardState=a;
   for(const [key,field] of Object.entries(fields)){field.applicable.value=a.current?.lines[key]?.applicability||'applicable';field.text.value=a.current?.lines[key]?.text||'';}
   files.replaceChildren(e('p','最多选择8文件；不选时自动取首8个已观察变动，不表示全仓覆盖。'));pickers=[];
   for(const path of catalog.paths){const checkbox=e('input');checkbox.type='checkbox';checkbox.checked=false;checkbox.onchange=invalidate;const label=e('label');label.append(checkbox,e('span',path));files.append(label);pickers.push({checkbox,path});}
   status.textContent='计划 v'+a.plan_revision+' · 可选附件 v'+(a.current?.attachment_revision||0)+' · 基线'+(catalog.baseline_available?'为当前run启动快照':'缺失，不造Diff')+' · 列表省略 '+catalog.omitted_paths+' 个路径';
  }
  function locate(hunkId,line,side){const card=report.querySelector?.('[data-hunk-id="'+hunkId+'"]');if(card){card.open=true;card.scrollIntoView?.({block:'nearest'});card.dataset.locatedLine=side+':'+line;}}
  function drawReport(c){
   hunkPickers=[];hunkSelectionDirty=false;
   report.replaceChildren(e('h3','0-Token hunk导览：阅读优先级不是验收等级'));
   for(const [priority,title] of [['must_review','必看：核心/状态候选'],['suggested_review','建议看：胶水/适配候选'],['foldable','可折叠：测试/文档候选，仍可能关键']]){
    const group=e('details');group.open=priority!=='foldable';const rows=c.report.hunks.filter(h=>h.priority===priority);group.append(e('summary',title+' · '+rows.length+' 段'));
    for(const h of rows){const chosen=e('input');chosen.type='checkbox';chosen.checked=c.model_input.diff?.hunks?.some(x=>x.hunk_id===h.hunk_id)||false;chosen.onchange=()=>{hunkSelectionDirty=true;status.textContent='hunk选择已改变，请先按勾选hunk重建模型材料；不会自动计费。';};hunkPickers.push({box:chosen,id:h.hunk_id});
     const card=e('details');card.dataset.hunkId=h.hunk_id;const label=e('label');label.append(chosen,e('span','选为模型审阅材料（最多6段）'));card.append(e('summary',h.path+' · '+h.hunk_id+' · 原'+h.old_start+'→新'+h.new_start),label,
     e('small','启发式分组，非语义证明 · '+h.old_sha256+' → '+h.new_sha256),e('p','意图关联：'+(h.intent_evidence_refs.join('、')||'没有已记录的路径关联，不猜目的')),
     e('pre',h.lines.map(x=>x.op+' 原'+(x.old??'—')+'/新'+(x.new??'—')+' '+x.text).join('\n')));group.append(card);}
    report.append(group);
   }
   report.append(e('h4','本地语法候选：不是已复现缺陷'));
   for(const f of c.report.local_findings)report.append(button(f.path+':'+f.line+' · '+f.observation,()=>locate(f.hunk_id,f.line,f.side)));
   report.append(e('pre',JSON.stringify({文件覆盖:c.report.files,本地核验矩阵:c.model_input.matrix,材料限制:c.model_input.limitations},null,2)));
  }
  function drawJob(job){
   const current=context&&job.context_id===context.context_id&&!job.stale&&job.validity?.current===true;
   status.textContent=(current?'只读模型审阅，不改变验收':'旧材料/未核对当前版本，不套用当前代码')+' · '+job.state+(job.cache_hit?' · 缓存命中，未新派发':'');advice.replaceChildren();
   if(job.result){advice.append(e('h3','模型审阅提示（假设，不是验证结果）'),e('p',job.result.summary));
    for(const f of job.result.findings){const card=e('article');card.append(e('p',f.observation||f.explanation),e('p','假设：'+(f.hypothesis||f.assessment)),e('p','建议：'+(f.recommendation||'补充对应证据后人工复核')),
     e('p','引用：'+f.evidence_refs.join('、')));if(f.hunk_id)card.append(button(f.path+':'+f.line+'（'+f.side+'）',()=>locate(f.hunk_id,f.line,f.side)));advice.append(card);}
    advice.append(e('pre',JSON.stringify({模型导览建议:job.result.navigation||[],未审hunk:job.result.unreviewed_hunk_ids||[],未送模型数量:job.result.omitted_model_hunks,限制:job.result.limitations},null,2)));
   }
   billing.textContent=JSON.stringify({job_id:job.job_id,purpose:job.purpose,cache_hit:job.cache_hit||false,cache_source_job_id:job.cache_source_job_id||null,usage_attempts:job.usage_attempts||[],missing_usage:job.missing_usage,error:job.error||null},null,2);
  }
  async function refreshJob(){if(!jobId)throw Error('尚无本页作业');const id=jobId,rev=revision;const j=await api('/api/tasks/'+tid+'/assistant/jobs/'+id);if(id!==jobId||rev!==revision)return;drawJob(j);
   if(['queued','running','cancel_requested'].includes(j.state)&&root.isConnected&&typeof setTimeout==='function'){if(timer)clearTimeout(timer);timer=setTimeout(()=>{if(root.isConnected)refreshJob().catch(err=>error.textContent=err.message);},1000);}
  }
  root.append(status,e('p','架构卡是可选、未验证的计划附件。保存不会自动批准或撤销已批准的hl_plan；不适用也要写理由。'),button('读取当前计划附件与文件目录',load),architecture,
   button('保存可选三行架构附件',async()=>{if(!cardState)throw Error('先读取当前计划');const lines={};for(const [key,f]of Object.entries(fields))lines[key]={applicability:f.applicable.value,text:f.text.value};
    await send('architecture-cards',{plan_revision:cardState.plan_revision,expected_attachment_revision:cardState.current?.attachment_revision||0,lines});invalidate();await load();}),
   files,purpose,button('准备版本化Diff与收货矩阵（0模型调用）',async()=>{const paths=pickers.filter(x=>x.checkbox.checked).map(x=>x.path);if(paths.length>8)throw Error('最多选择8个文件');
    const rev=revision,r=await send('review-contexts',{purpose:purpose.value,...(paths.length?{paths}:{})});if(rev!==revision)return;context=r.context;jobId=null;drawReport(context);status.textContent='材料冻结 · '+context.context_id+' · 120秒有效，尚未调用模型';}),report,
   button('按勾选hunk重建模型材料（0模型调用）',async()=>{if(!context)throw Error('先准备当前材料');const ids=hunkPickers.filter(x=>x.box.checked).map(x=>x.id);if(ids.length>6)throw Error('最多选择6段hunk');
    const rev=revision,r=await send('review-contexts',{purpose:context.purpose,paths:context.paths,hunk_ids:ids});if(rev!==revision)return;context=r.context;jobId=null;drawReport(context);advice.replaceChildren();status.textContent='已按勾选hunk冻结新材料，尚未调用模型';}),
   button('请求高信号审阅（可能新增计费）',async()=>{if(!context)throw Error('先准备当前材料');if(hunkSelectionDirty)throw Error('hunk选择已改变，先重建模型材料');if(!await UIForms.confirm({title:'请求只读审阅',message:'结果是审阅假设，不修改核验状态，不执行工具；缓存未命中时新增模型费用。',confirmText:'确认审阅',cancelText:'取消'}))return;
    const rev=revision,r=await send('assistant/jobs',{purpose:context.purpose,context_id:context.context_id,confirm_additional_cost:true});if(rev!==revision)return;jobId=r.job.job_id;await refreshJob();}),
   button('刷新审阅与独立账单',refreshJob),button('取消本页审阅',async()=>{if(!jobId)throw Error('没有本页作业');await send('assistant/jobs/'+jobId+'/cancel',{});await refreshJob();}),advice,billing,error);
  return root;
 }
};
