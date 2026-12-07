/* Optional read-only jobs. View gestures never dispatch a model request. */
;(function(scope){
 'use strict'
 const el=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n}
 function mount({api,getState,getPreferences,trustedSource,focusNode,evidence}){
  const $=id=>document.getElementById(id),running=new Set(['queued','running','cancel_requested'])
  let signature='',ticket=0,prepared=null,pending=null,activeId=null,activeSignature=null,available=false,polling=false
  const selection=()=>{const s=getState(),p=getPreferences();return{snapshot:s.displayed?.snapshot_id,node:s.selected,ref:s.evidence?.ref,p:{familiarity:p.familiarity,goal_mode:p.goal_mode},analogy:$('explain-analogy').checked}}
  const key=()=>JSON.stringify(selection())
  function note(t){$('explain-status').textContent=t}
  function invalidate(){ticket++;prepared=null;pending=null;$('explain-confirm').disabled=true;$('explain-result').replaceChildren();note('所读版本、偏好或证据选择已改变；旧解读不沿用。')}
  function sync(){const k=key();if(k!==signature){signature=k;invalidate()}buttons()}
  function buttons(){
   $('storyline-explainer').disabled=!available||!getState().displayed
   $('evidence-explainer').disabled=!available||!getState().selected||!!getState().projection?.nodes?.find(n=>n.id===getState().selected)?.view_only
   $('explain-cancel').disabled=!activeId
  }
  function isCurrent(t,sid){return t===ticket&&getState().displayed?.snapshot_id===sid}
  async function prepare(purpose){
   sync();const t=++ticket,s=selection();prepared=null;pending=null;$('explain-result').replaceChildren();$('explanation-panel').hidden=false;$('explain-confirm').disabled=true
   if(!trustedSource){note('独立阅读台未连接受信宿主桥，仍可使用全部本地阅读功能。');return}
   const body={snapshot_id:s.snapshot,purpose,...s.p,analogy_enabled:s.analogy}
   if(purpose==='evidence_explain'){body.node_id=s.node;if(s.ref)body.evidence_refs=[s.ref]}
   note('正在冻结所读快照并脱敏；尚未调用模型。')
   try{
    const v=await api('/api/reader/explanations/context',body)
    if(!isCurrent(t,s.snapshot))return
    prepared=v.context;note('将发送 seq '+prepared.identity.through_seq+' · '+s.p.familiarity+' · '+prepared.input_bytes+' B 脱敏摘要。'+(s.analogy?'类比必须附边界。':'不生成生活类比。')+' 原录像未挂载，仅解释持久化摘要；确认后才产生模型费用。')
    $('explain-confirm').disabled=false
   }catch(e){if(isCurrent(t,s.snapshot))note('无法准备只读串讲：'+e.message)}
  }
  function render(j){
   const host=$('explain-result');host.replaceChildren()
   if(j.stale){note('来源或内容已失效；结果已隐藏，未重新派发。');return}
   note('只读串讲：'+j.state+(j.cache_hit?' · 缓存命中，本次未派发':'')+(j.error?' · '+j.error:''))
   const usage=el('section');usage.append(el('strong','串讲独立账单（不混入工作 Agent）'))
   for(const a of j.usage_attempts||[]){usage.append(el('p','尝试 '+a.attempt+'：'+(a.missing_usage?'宿主未上报，费用未知':JSON.stringify(a.usage))))}
   if(j.cache_hit)usage.append(el('p','复用结果；不复制缓存来源的旧账单。'))
   host.append(usage)
   const reality=j.verification_reality||j.result?.verification_reality
   if(reality)host.append(el('p','验证实况（后端核定）：'+(reality.real_user_confirmed?'已绑定正式验收范围':'未绑定真实验收')+' · '+reality.summary.required_verified+'/'+reality.summary.required_total+' 必需项有匹配实证。串讲不改变此等级。'))
   if(!j.result)return
   const r=j.result
   host.append(el('h2',r.plain_summary),el('p','仅基于脱敏持久化摘要，不是原始日志全文；不是执行、审批或验收凭证。'))
   for(const b of r.beats||[r]){
    const card=el('article');card.className='step4-card';const node=el('button','定位 '+b.node_id);node.onclick=()=>focusNode(b.node_id);card.append(node)
    for(const [k,label] of [['observed_facts','客观观察'],['model_claims','原 Agent 自述'],['plain_interpretation','白话解读'],['missing_evidence','缺证项']])card.append(el('h3',label),el('p',b[k]||'未提供；不补造事实'))
    for(const ref of b.evidence_refs){const link=el('button',ref);link.onclick=()=>evidence(ref);card.append(link)}host.append(card)
   }
   if(r.analogy){const a=el('article');a.className='step4-card';a.append(el('h3','可选类比 · 不是事实证据'));for(const [k,label] of [['relation_mapping','关系映射'],['valid_scope','适用范围'],['mismatch_boundary','类比边界']])a.append(el('strong',label),el('p',r.analogy[k]));host.append(a)}
  }
  async function refresh(){
   sync();if(!trustedSource||polling||!getState().displayed)return
   polling=true;const t=ticket,sid=getState().displayed.snapshot_id
   try{
    const v=await api('/api/reader/explanations/state?'+new URLSearchParams({snapshot_id:sid}))
    if(!isCurrent(t,sid))return
    available=v.explainer_available===true
    if(!available&&!activeId)note('串讲暂不可用：'+(v.reason||'没有可用宿主')+'；本地四视图和证据阅读不受影响。')
    if(!activeId){const inflight=(v.jobs||[]).find(x=>running.has(x.state));if(inflight){activeId=inflight.job_id;activeSignature=null;note('此来源有在途串讲作业，可取消；不把其他阅读偏好的结果套进当前画面。')}}
    const j=(v.jobs||[]).find(x=>x.job_id===activeId)
    if(j){if(activeSignature===signature)render(j);if(!running.has(j.state))activeId=null}
   }catch(e){if(isCurrent(t,sid)){available=false;note('只读作业状态暂不可用：'+e.message+'；不会自动重发。')}}
   finally{polling=false;buttons()}
  }
  $('storyline-explainer').textContent='✨ 按需用大白话串讲一遍';$('storyline-explainer').onclick=()=>prepare('storyline_explain')
  $('evidence-explainer').onclick=()=>prepare('evidence_explain');$('explain-analogy').onchange=()=>{invalidate();signature=key()}
  $('explain-confirm').onclick=async()=>{
   sync();if(!prepared)return
   if(!pending)pending={request_id:crypto.randomUUID(),purpose:prepared.purpose,context_id:prepared.context_id,confirm_additional_cost:true}
   const t=ticket,sid=getState().displayed.snapshot_id;$('explain-confirm').disabled=true
   try{const v=await api('/api/reader/explanations/jobs',pending);if(!isCurrent(t,sid))return;activeId=v.job.job_id;activeSignature=signature;pending=null;prepared=null;render(v.job);await refresh()}
   catch(e){if(isCurrent(t,sid)){note('提交回执未知或被拒：'+e.message+'。再次确认会复用原请求 ID，不自动补发。');$('explain-confirm').disabled=false}}
   buttons()
  }
  $('explain-cancel').onclick=async()=>{if(!activeId)return;try{await api('/api/reader/explanations/cancel',{request_id:crypto.randomUUID(),job_id:activeId});await refresh()}catch(e){note('取消回执未知：'+e.message+'；上游费用不能按零计算。')}}
  $('explain-refresh').onclick=refresh
  if(!trustedSource){note('独立阅读台未接宿主模型桥；串讲禁用，4-A 阅读保持可用。');buttons()}
  else refresh()
  const timer=setInterval(refresh,2000)
  return{sync,refresh,invalidate,prepare,stop:()=>clearInterval(timer)}
 }
 scope.HumanloopExplainer={mount}
})(globalThis)
