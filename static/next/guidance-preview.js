'use strict';
globalThis.GuidancePreview = {
 mount(api,tid,getGuidance) {
  const e=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
  const root=e('details');root.className='guidance-preview';root.append(e('summary','只读指导预演 · 不发送给工作Agent'));
  const selection=e('select'),status=e('p','先填写上方指导；预演不执行工具，也不代表真实试跑结果。'),contextView=e('pre'),columns=e('section'),usage=e('pre'),error=e('p');
  columns.className='preview-columns';selection.setAttribute?.('aria-label','预演参考锚点');
  const fallback=()=>{const o=e('option','当前实时上下文（未建立语义锚点）');o.value='';return o;};selection.append(fallback());selection.value='';
  let context=null,preparedText=null,jobId=null,pollTimer=null,revision=0;
  const button=(label,fn)=>{const b=e('button',label);b.type='button';b.onclick=async()=>{b.disabled=true;try{await fn();error.textContent='';}catch(err){error.textContent=err.message;}finally{b.disabled=false;}};return b;};
  function invalidate(){revision++;context=null;preparedText=null;if(pollTimer)clearTimeout(pollTimer);pollTimer=null;status.textContent='指导或参考锚点已改变，旧预演不适用于当前输入；请重新准备。';columns.replaceChildren();}
  selection.onchange=invalidate;
  async function send(suffix,body){const c=await api('/api/tasks/'+tid+'/control');return HLBPendingWrites.send(api,'/api/tasks/'+tid+'/'+suffix,{run_id:c.run_id,epoch:c.epoch,binding_revision:c.binding_revision,...body});}
  async function sources(){const s=await api('/api/tasks/'+tid+'/decision-sources');selection.replaceChildren(fallback());for(const source of s.sources)for(const anchor of source.anchors){const o=e('option',source.source_id+' · '+anchor.node_id+' · seq '+anchor.snapshot_seq);o.value=JSON.stringify({source_id:source.source_id,anchor_id:anchor.anchor_id});selection.append(o);}selection.value='';invalidate();}
  function draw(job){
   const localCurrent=context&&job.context_id===context.context_id&&getGuidance()===preparedText;
   const current=localCurrent&&!job.stale&&job.validity?.current===true;
   status.textContent=(current?'只读推演（非执行证据）':'旧预演／未核对当前输入，不适用当前指导')+' · '+job.state+(job.cache_hit?' · 缓存命中，未新派发':'');
   columns.replaceChildren();
   if(job.result){
    for(const [key,label] of [['predictions','预测行动（不代表已执行）'],['assumptions','隐含假设'],['uncovered','未覆盖与不确定性']]){
     const col=e('section');col.append(e('h4',label));
     const rows=job.result[key]||[];if(!rows.length)col.append(e('p','未给出；不自动推断为没有风险。'));
     for(const item of rows){const card=e('article');card.append(e('p',item.action||item.text),e('small','存疑：'+(item.uncertainty||'未补充')));
      if(item.paths?.length)card.append(e('p','预计触及（不是已修改）：'+item.paths.join('、')));
      if(item.contract_effect)card.append(e('p','合同影响预测：'+item.contract_effect));
      if(item.evidence_refs.length)card.append(e('p','引用：'+item.evidence_refs.join('、')));col.append(card);}
     columns.append(col);
    }
   }
   usage.textContent=JSON.stringify({job_id:job.job_id,purpose:job.purpose,cache_hit:job.cache_hit||false,cache_source_job_id:job.cache_source_job_id||null,
    billing_status:job.billing_status||'以实际usage为准；缺失不记0',attempts:job.attempts,usage_attempts:job.usage_attempts||[],missing_usage:job.missing_usage,
    freshness:job.validity,error:job.error||null},null,2);
  }
  async function refresh(){if(!jobId)throw Error('没有本页预演作业');const before=revision,id=jobId;const j=await api('/api/tasks/'+tid+'/assistant/jobs/'+id);if(id!==jobId||before!==revision)return;draw(j);
   if(['queued','running','cancel_requested'].includes(j.state)&&root.isConnected&&typeof setTimeout==='function'){
    if(pollTimer)clearTimeout(pollTimer);pollTimer=setTimeout(()=>{pollTimer=null;if(root.isConnected)refresh().catch(err=>{error.textContent=err.message;});},1000);
   }
  }
  root.append(status,e('p','使用当前运行合同与当前文件观测；历史锚点不恢复旧磁盘。预演失败或超时不阻塞原指导发送和同步门禁。'),button('读取本任务可用锚点',sources),selection,
   button('准备只读预演上下文（0模型调用）',async()=>{const text=getGuidance();if(!text.trim())throw Error('先填写上方指导');
    const before=revision;const r=await send('decision-contexts',{guidance:text,...(selection.value?{anchor_selection:JSON.parse(selection.value)}:{})});
    if(before!==revision||text!==getGuidance())return;context=r.context;preparedText=text;jobId=null;
    status.textContent='上下文已冻结 · '+context.context_id+' · 最长120秒有效；尚未调用模型';contextView.textContent=JSON.stringify(context.model_input,null,2);columns.replaceChildren();}),contextView,
   button('请求只读推演（可能新增计费）',async()=>{if(!context||getGuidance()!==preparedText)throw Error('先准备当前指导与锚点的上下文');
    if(!await UIForms.confirm({title:'请求只读推演',message:'不会发送给工作Agent，不执行工具；缓存未命中时会产生模型费用。预测不等于实际试跑。',confirmText:'确认推演',cancelText:'取消'}))return;
    const before=revision;const r=await send('assistant/jobs',{purpose:'guidance_preview',context_id:context.context_id,confirm_additional_cost:true});
    if(before!==revision)return;jobId=r.job.job_id;await refresh();}),button('刷新推演与独立账单',refresh),
   button('取消本页预演（不保证上游立即停止计费）',async()=>{if(!jobId)throw Error('没有本页预演');await send('assistant/jobs/'+jobId+'/cancel',{});await refresh();}),columns,usage,
   button('打开既有隔离分支入口（另行确认）',async()=>{const target=document.getElementById('branch-workbench');if(!target)throw Error('主面板分支入口不可用');
    if(selection.value&&typeof globalThis.HLBBranchReference==='function')await globalThis.HLBBranchReference({...JSON.parse(selection.value),guidance:getGuidance()});
    target.open=true;target.scrollIntoView?.({block:'nearest'});status.textContent='已打开既有分支入口；请在那里选择书签、预览并独立确认创建/绑定/启动。本预演没有创建分支。';}),error);
  return {root,invalidate};
 }
};
