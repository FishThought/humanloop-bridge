/* Optional post-acceptance practice. No automatic model calls or task writes. */
;(function(scope){
 'use strict'
 const el=(t,text)=>{const n=document.createElement(t);if(text!==undefined)n.textContent=text;return n}
 function mount({api,getState,getPreferences,trustedSource,focusNode,evidence}){
  const $=id=>document.getElementById(id),running=new Set(['queued','running','cancel_requested'])
  let snapshot=null,ticket=0,current=null,inflight=null,polling=false,pending=new Map()
  const same=t=>t===ticket&&snapshot===getState().displayed?.snapshot_id
  function message(t){$('study-status').textContent=t}
  function mask(v){document.body.dataset.studyPredicting=String(v)}
  async function post(action,body){
   const key=action+JSON.stringify(body);if(!pending.has(key))pending.set(key,{...body,request_id:crypto.randomUUID()})
   const result=await api('/api/reader/study/'+action,pending.get(key));pending.delete(key);return result
  }
  function reset(){ticket++;current=null;inflight=null;$('study-panel').hidden=true;$('study-content').replaceChildren();mask(false)}
  async function sync(){
   const sid=getState().displayed?.snapshot_id;if(sid===snapshot)return
   reset();snapshot=sid;$('study-open').disabled=true
   if(!trustedSource||!sid){$('study-open').title='独立阅读台无受信学习服务；仍可浏览过程。';return}
   const t=ticket
   try{const c=await api('/api/reader/study/candidates?'+new URLSearchParams({snapshot_id:sid}));if(!same(t))return
    $('study-open').disabled=!c.eligible||!c.candidates.length;$('study-open').title=c.reason_codes.join(' / ')||'仅按需进入；不会自动出题或调用模型'
   }catch(e){if(same(t))$('study-open').title='学习资格未知：'+e.message}
  }
  function frame(host,f,label){
   host.append(el('h3',label+' · 截至 seq '+f.through_seq))
   if(f.goal)host.append(el('p','当时记录的目标：'+(typeof f.goal==='string'?f.goal:JSON.stringify(f.goal))))
   for(const c of f.known_criteria||[])host.append(el('small','当时可见要求：'+c.text+'（'+c.status+'）'))
   for(const item of f.nodes){const n=item.node,card=el('article');card.className='step4-card';card.append(el('strong',n.title),el('p',n.outcome_line||'未记录结果'),el('small','依据：'+n.outcome_basis+'；不自动等于验收'))
    // Only post-observation frames expose navigation; before mode cannot open future tree via this panel.
    if(current.state!=='predicting'){
     const b=el('button','定位 '+n.node_id);b.onclick=()=>focusNode(n.node_id);card.append(b)
     for(const ref of n.evidence_refs){const b=el('button',ref);b.onclick=()=>evidence(ref);card.append(b)}
    }
    host.append(card)
   }
  }
  function render(s){
   current=s;const out=$('study-content');out.replaceChildren();$('study-panel').hidden=false
   mask(s.state==='predicting'&&!s.stale)
   message(s.stale?'来源或验收已失效，不展示旧教材；可以删除本机记录。':'仅作自我练习，不测评对错 · '+s.familiarity+' · 目标约90秒，已用 '+s.elapsed_seconds+' 秒 · 追问 '+s.followups_used+'/2')
   $('study-delete').disabled=false;$('study-predict').hidden=s.state!=='predicting'||s.stale;$('study-prediction').hidden=s.state!=='predicting'||s.stale
   $('study-reveal').hidden=s.stale||s.state!=='predicting';$('study-generate').hidden=s.stale||s.state==='predicting'
   $('study-followup').hidden=s.stale||s.state==='predicting'||s.followups_used>=2;$('study-learner-turn').hidden=$('study-followup').hidden
   $('study-generate').disabled=(s.jobs||[]).some(j=>j.purpose==='study_guide_generate');$('study-cancel').disabled=true
   if(s.stale)return
   out.append(el('p',s.notice),el('p','如果此前浏览过后续，本次只作练习，不是盲测。原只读历史权限没有撤销；防剧透限定本学习接口与呈现。'))
   frame(out,s.before,'当时已有线索')
   if(s.state==='predicting'){out.append(el('h3',s.question),el('p','请先记录一句预测，或点击直接看对照；此时服务端不返回 after_cut、换路理由或后续结果。'));return}
   const cols=el('section');cols.className='study-comparison';const left=el('section'),right=el('section')
   left.append(el('h3','你的事前预测（不按路线是否一致判错）'))
   const p=(s.turns||[]).find(t=>t.kind==='prediction');left.append(el('p',p?p.text:'已显式跳过预测／程序员档默认直看对照'))
   frame(right,s.after,'记录中的观察');right.append(el('p','记录的换路说法：'+s.recorded_transition.reason),el('small','理由依据：'+s.recorded_transition.reason_basis+'；不是反事实或唯一最优证明'))
   cols.append(left,right);out.append(cols,el('p',s.pitfall_notice))
   for(const t of s.turns||[]){if(!t.result)continue;const box=el('article');box.className='step4-card';const r=t.result
    if(t.kind==='explanation'){box.append(el('h3','可选解析 · 不是验收凭证'),el('p',r.explanation),el('p',r.alternatives_note),el('strong','避坑卡'),el('p',r.pitfall_card.lesson),el('strong','适用边界'),el('p',r.pitfall_card.boundary))}
    else if(t.kind==='followup')box.append(el('h3','可选追问 · 可以不答'),el('p',r.socratic_question),el('p',r.feedback),el('p',r.uncertainty))
    out.append(box)
   }
   for(const j of s.jobs||[]){const box=el('article');box.append(el('strong',j.purpose+' · '+j.state+(j.error?' · '+j.error:'')))
    for(const a of j.usage_attempts||[])box.append(el('p','尝试 '+a.attempt+'：'+(a.missing_usage?'宿主未上报，费用未知':JSON.stringify(a.usage))))
    out.append(box);if(running.has(j.state)){inflight=j.job_id;$('study-cancel').disabled=false}
   }
   if(s.followups_used>=2)out.append(el('p','已到两轮硬上限，回到对照，不再发起下一轮。'))
  }
  async function refresh(){
   if(!current||polling)return
   polling=true;const t=ticket,sid=current.session_id
   try{const s=await api('/api/reader/study/state?'+new URLSearchParams({session_id:sid}));if(same(t)&&current?.session_id===sid)render(s)}catch(e){if(same(t))message('读取复盘状态失败：'+e.message+'；不会自动重发模型作业。')}finally{polling=false}
  }
  $('study-open').onclick=async()=>{
   const t=++ticket,sid=snapshot;$('study-panel').hidden=false;$('study-content').replaceChildren();message('核对已确认验收与持久化前后快照；尚未调用模型。')
   try{const [c,h]=await Promise.all([api('/api/reader/study/candidates?'+new URLSearchParams({snapshot_id:sid})),api('/api/reader/study/sessions?'+new URLSearchParams({snapshot_id:sid}))]);if(!same(t))return
    for(const [i,p] of c.candidates.entries()){const b=el('button','开始决策点 '+(i+1)+'（前缀 seq '+p.prefix_cut+'）');b.onclick=async()=>{try{const s=await post('sessions',{snapshot_id:sid,pivot_id:p.pivot_id,familiarity:getPreferences().familiarity});if(same(t))render(s)}catch(e){message('无法开始复盘：'+e.message)}};$('study-content').append(b)}
    for(const old of h.sessions){const b=el('button','继续本机复盘 '+old.familiarity+' · '+old.state);b.onclick=async()=>{const s=await api('/api/reader/study/state?'+new URLSearchParams({session_id:old.session_id}));if(same(t))render(s)};$('study-content').append(b)}
    message(c.eligible?'自行选择一个决策点；最多两轮追问，随时可跳过。':'未具备学习资格，只能浏览过程。')
   }catch(e){if(same(t))message('无法准备复盘：'+e.message)}
  }
  async function act(action,body){const t=ticket;try{await post(action,{session_id:current.session_id,...body});if(same(t))await refresh()}catch(e){if(same(t))message('复盘操作未完成：'+e.message+'；重试保留同一请求ID。')}}
  $('study-predict').onclick=()=>act('predict',{prediction:$('study-prediction').value})
  $('study-reveal').onclick=()=>act('reveal',{})
  $('study-generate').onclick=()=>act('jobs',{purpose:'study_guide_generate',learner_turn:null,confirm_additional_cost:true})
  $('study-followup').onclick=()=>act('jobs',{purpose:'study_guide_followup',learner_turn:$('study-learner-turn').value,confirm_additional_cost:true})
  $('study-cancel').onclick=()=>inflight&&act('cancel',{job_id:inflight})
  $('study-delete').onclick=async()=>{if(!current)return;try{const v=await post('delete',{session_id:current.session_id});reset();$('study-panel').hidden=false;message(v.local_records_deleted?'本机学习记录已删除；不是介质安全擦除，也不能撤回已派发给上游的内容。':'删除状态未知')}catch(e){message('删除回执未知：'+e.message)}}
  $('study-close').onclick=()=>{reset();message('已返回阅读，未发起任何额外模型作业；在途作业需单独取消。')}
  sync();const timer=setInterval(()=>{sync();refresh()},2000)
  return{sync,refresh,reset,stop:()=>clearInterval(timer)}
 }
 scope.HumanloopStudy={mount}
})(globalThis)
