'use strict';
globalThis.ContractWorkbench = {
 mount(api,tid,onChange=()=>{}) {
  const e=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
  const root=e('details');root.className='contract-workbench';root.append(e('summary','正式契约 · 智能建议 · 双轨收货单'));
  const status=e('p','尚未加载；建议默认关闭，不会自动确认条款'),errors=e('pre'),versions=e('pre');
  const objective=e('textarea');objective.maxLength=8000;objective.rows=2;objective.placeholder='目标（改目标需暂停并重批计划）';
  const editor=e('section'),draftView=e('pre'),suggestionView=e('section'),jobsView=e('pre'),questions=e('section'),matrixView=e('section'),receipts=e('pre');
  const criterionPicker=e('select');criterionPicker.dataset.role='criterion-picker';criterionPicker.setAttribute?.('aria-label','选择验证或产物观测条款');
  let state=null,assistant=null,draft=null,rows=[],suggestions=[],generation=0;
  const input=(placeholder,value='')=>{const n=e('textarea');n.rows=2;n.placeholder=placeholder;n.value=value;return n;};
  const button=(label,fn)=>{const b=e('button',label);b.type='button';b.onclick=async()=>{b.disabled=true;try{await fn();errors.textContent='';}catch(err){errors.textContent=err.message;}finally{b.disabled=false;}};return b;};
  async function send(suffix,body={}) {
   const c=await api('/api/tasks/'+tid+'/control');
   const result=await HLBPendingWrites.send(api,'/api/tasks/'+tid+'/'+suffix,{run_id:c.run_id,epoch:c.epoch,binding_revision:c.binding_revision,...body});
   onChange();return result;
  }
  function add(item={}) {
   const card=e('fieldset'),kind=e('select');
   for(const [v,label] of [['evidence_check','交付核验'],['deterministic_gate','同步拦截：保护路径'],['advisory','仅提醒']]){const n=e('option',label);n.value=v;kind.append(n);}
   kind.value=item.kind||'advisory';
   const text=input('要求是什么',item.text||''),scope=input('范围：每行一个工作区路径；保护路径可显式指定外部禁区',(item.scope||[]).join('\n')),
    reason=input('通俗理由',item.reason||''),example=input('场景例子',item.example||'');
   const recipe=e('select');for(const [v,label] of [['manual','人工核验（不自动亮绿）'],['unittest_summary_v1','命名配方：unittest 受测版本核验']]){const n=e('option',label);n.value=v;recipe.append(n);}recipe.value=item.check?.recipe_id||'manual';
   const row={item,kind,text,scope,reason,example,recipe,removed:false};rows.push(row);
   card.append(kind,text,scope,reason,example,recipe,button('移除此草稿项',()=>{row.removed=true;card.hidden=true;draft=null;}));editor.append(card);draft=null;
  }
  function values(){return rows.filter(x=>!x.removed).map(x=>({...(x.item.criterion_id?{criterion_id:x.item.criterion_id}:{}),text:x.text.value,kind:x.kind.value,
   scope:x.scope.value.split('\n').map(s=>s.trim()).filter(Boolean),check:x.kind.value==='deterministic_gate'?{kind:'protected_paths'}:x.kind.value==='evidence_check'&&x.recipe.value!=='manual'?{recipe_id:x.recipe.value}:{},
   reason:x.reason.value,example:x.example.value,origin:x.item.origin||'user_refinement',evidence_refs:x.item.evidence_refs||[]}));}
  function loadEditor(){rows=[];editor.replaceChildren();objective.value=state.current.objective;for(const item of state.current.items)add(item);draft=null;draftView.textContent='草稿尚未提交，所有编辑均不生效';}
  function drawAssistant(){
   suggestionView.replaceChildren();suggestions=[];
   const valid=(assistant.jobs||[]).find(j=>j.purpose==='contract_draft'&&j.state==='succeeded'&&!j.stale&&j.result?.context_id===assistant.context.context_id);
   for(const s of valid?.result?.suggestions||[]){const checkbox=e('input');checkbox.type='checkbox';checkbox.checked=false;const label=e('label');
    label.append(checkbox,e('strong',s.text),e('p','理由：'+s.reason),e('p','例子：'+s.example),e('small','草稿 · '+s.enforcement_support));suggestionView.append(label);suggestions.push({checkbox,item:s});}
   questions.replaceChildren();
   for(const q of assistant.questions||[]){const box=e('section');box.append(e('p',q.question+'（可跳过）'));
    if(q.answer_id!=null)box.append(e('p','已选择：'+q.answer_id));
    else if(q.context_id!==assistant.context.context_id)box.append(e('p','问题所依赖上下文已改变，请按当前计划重新请求建议；不会自动计费。'));
    else for(const option of [...q.options,{id:'skip',label:'跳过'},{id:'unknown',label:'暂不确定'}])box.append(button(option.label,async()=>{await send('assistant/answers',{question_id:q.question_id,answer_id:option.id});await refresh();}));questions.append(box);}
   jobsView.textContent=JSON.stringify({开关:assistant.settings.enabled,已用澄清轮数:assistant.settings.rounds,总上限:2,
    作业:(assistant.jobs||[]).map(j=>({job_id:j.job_id,state:j.state,stale:j.stale||false,attempts:j.attempts,retry_count:j.retry_count,
     usage:j.usage??null,usage_attempts:j.usage_attempts||[],missing_usage:j.missing_usage,error:j.error||null}))},null,2);
  }
  async function refresh(){
   const current=++generation;
   const [s,a]=await Promise.all([api('/api/tasks/'+tid+'/contracts'),api('/api/tasks/'+tid+'/assistant')]);if(current!==generation)return;
   state=s;assistant=a;status.textContent='合同 v'+s.current.version+' · 门禁 v'+s.current.gate_revision+' · '+s.current.status+' · 确认不等于已验证';
   const chosen=criterionPicker.value;criterionPicker.replaceChildren();
   for(const item of s.current.items){const option=e('option',item.text+' · '+item.enforcement_support);option.value=item.criterion_id;criterionPicker.append(option);}
   criterionPicker.value=s.current.items.some(i=>i.criterion_id===chosen)?chosen:(s.current.items[0]?.criterion_id||'');
   versions.textContent=JSON.stringify(s.versions.map(v=>({version:v.version,status:v.status,change_kind:v.change_kind,hash:v.content_hash})),null,2);
   drawAssistant();
  }
  root.append(status,button('读取合同与建议',refresh),button('从当前合同载入编辑器',async()=>{await refresh();loadEditor();}),objective,editor,button('添加草稿条款',()=>add()),
   button('生成待确认草稿',async()=>{if(!state)await refresh();const r=await send('contracts/drafts',{expected_contract_version:state.current.version,objective:objective.value,items:values()});draft=r.draft;draftView.textContent=JSON.stringify(draft,null,2);}),draftView,
   button('明确确认本份草稿',async()=>{if(!draft)throw Error('先生成并核对完整草稿');
    if(!await UIForms.confirm({title:'确认正式契约',message:'仅确认下方草稿；门禁或目标变化需先暂停并重新审批计划。',confirmText:'确认生效',cancelText:'取消'}))return;
    const r=await send('contracts/confirm',{expected_contract_version:draft.base_version,draft_id:draft.draft_id,expected_diff_hash:draft.diff_hash});draft=null;draftView.textContent=r.requires_plan_review?'已生效：须重新提交计划审批，仍保持暂停':'已生效：原计划批准保留';await refresh();}),
   button('启用智能合同建议（会调用模型）',async()=>{if(!await UIForms.confirm({title:'启用按需模型建议',message:'最多两轮澄清，建议不会自动确认。供应商可能与实时翻译共享限流。',confirmText:'同意模型调用',cancelText:'取消'}))return;
    await send('assistant/settings',{enabled:true,consent_model_calls:true});await refresh();}),
   button('关闭智能建议',async()=>{await send('assistant/settings',{enabled:false});await refresh();}),
   button('按当前计划请求建议（新增计费）',async()=>{await refresh();await send('assistant/jobs',{purpose:'contract_draft',context_id:assistant.context.context_id,confirm_additional_cost:true});await refresh();}),
   button('刷新建议结果与独立账单',refresh),jobsView,
   button('取消尚未结束的建议作业',async()=>{await refresh();const j=assistant.jobs.find(j=>['queued','running','cancel_requested'].includes(j.state));if(!j)throw Error('没有在飞作业');await send('assistant/jobs/'+j.job_id+'/cancel');await refresh();}),
   suggestionView,button('采纳勾选建议到编辑器（不生效）',()=>{for(const x of suggestions)if(x.checkbox.checked)add(x.item);}),questions,
   button('读取确定性双轨收货单',async()=>{const m=await api('/api/tasks/'+tid+'/delivery-matrix');matrixView.replaceChildren(e('h3','真实性：未识别的自然语言不作结论'),e('pre',JSON.stringify(m.claims,null,2)),e('h3','正式条款达成：仅有效匹配凭证亮绿'));
    for(const c of m.criteria){const card=e('article',c.text+' · '+c.status);card.dataset.verification=c.status;matrixView.append(card);}matrixView.append(e('pre',JSON.stringify(m.report_identity,null,2)));}),matrixView,
   criterionPicker,button('准备选中配方（不执行测试）',async()=>{await refresh();const c=state.current.items.find(i=>i.criterion_id===criterionPicker.value&&i.enforcement_support==='receipt_required');if(!c)throw Error('所选条款未确认可核验配方');
    const r=await send('verification/prepare',{criterion_id:c.criterion_id,recipe_id:'unittest_summary_v1',expected_contract_version:state.current.version});receipts.textContent=JSON.stringify(r,null,2);}),
   button('读取验证凭证及当前有效性',async()=>{receipts.textContent=JSON.stringify(await api('/api/tasks/'+tid+'/verification/receipts'),null,2);}),receipts,
   button('仅采集当前产物观测（不证明已测试）',async()=>{await refresh();const c=state.current.items.find(i=>i.criterion_id===criterionPicker.value&&i.scope.length);if(!c)throw Error('所选条款没有范围');
    receipts.textContent=JSON.stringify(await send('verification/observe',{criterion_id:c.criterion_id,expected_contract_version:state.current.version}),null,2);}),
   e('p','原始日志缺完整文件版本时保持证据不足；测试后才采hash不能证明测试时版本。'),versions,errors);
  return root;
 }
};
