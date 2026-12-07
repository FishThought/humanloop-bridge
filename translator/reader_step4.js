/* Local presentation only: never sends jobs or control writes. */
;(function (scope) {
 'use strict'
 const familiarities=['novice','intermediate','expert'],goals=['supervise','debug','review_study'],views=['storyline','tree','artifacts','pivots']
 const el=(tag,text)=>{const x=document.createElement(tag);if(text!==undefined)x.textContent=text;return x}
 function mount({api,getState,focusNode,locateNode,evidence,onPreferencesChange=()=>{}}) {
  const $=id=>document.getElementById(id)
  let pref={familiarity:'novice',goal_mode:'supervise',view:'storyline'},payload=null,serial=0
  try{const p=JSON.parse(localStorage.getItem('humanloop.reader.preferences.v1')||'{}');for(const [key,valid] of [['familiarity',familiarities],['goal_mode',goals],['view',views]])if(valid.includes(p[key]))pref[key]=p[key]}catch{}
  const launch=new URLSearchParams(location.hash.replace(/^#/,''));if(views.includes(launch.get('view')))pref.view=launch.get('view');if(goals.includes(launch.get('goal')))pref.goal_mode=launch.get('goal')
  function apply(){
   $('step4-familiarity').value=pref.familiarity;$('step4-goal').value=pref.goal_mode
   document.body.dataset.familiarity=pref.familiarity;document.body.dataset.readerView=pref.view
   $('storyline').hidden=pref.view!=='storyline';$('step4-content').hidden=!['artifacts','pivots'].includes(pref.view)
   for(const b of document.querySelectorAll('[data-reader-view]'))b.setAttribute('aria-selected',String(b.dataset.readerView===pref.view))
   try{localStorage.setItem('humanloop.reader.preferences.v1',JSON.stringify(pref))}catch{}
  }
  function terms(){
   if(!payload)return
   const host=$('step4-terms'),q=$('step4-term-query').value.trim().toLowerCase(),source=JSON.stringify(payload.views.storyline).toLowerCase();host.replaceChildren()
   $('step4-glossary-revision').textContent=payload.glossary.glossary_revision
   for(const e of payload.glossary.entries){
    if(q&&![e.term,...e.aliases].some(t=>t.toLowerCase().includes(q)))continue
    const d=el('details'),s=el('summary',e.term)
    if(pref.familiarity==='novice'&&[e.term,...e.aliases].some(t=>source.includes(t.toLowerCase())))s.className='step4-term-match'
    d.append(s,el('p',e.plain_role),el('small',e.not_proven_note));host.append(d)
   }
  }
  function linked(host,title,refs=[],ids=[]){
   const box=el('article');box.className='step4-card';box.append(el('strong',title))
   const sid=payload.display_snapshot_id
   for(const id of ids){const b=el('button','定位关联节点 '+id);b.onclick=()=>{if(getState().displayed?.snapshot_id===sid)locateNode({node_id:id},sid)};box.append(b)}
   for(const ref of refs){const b=el('button',ref);b.onclick=()=>{if(getState().displayed?.snapshot_id===sid)evidence(ref)};box.append(b)}
   host.append(box);return box
  }
  function render(){
   if(!payload||getState().displayed?.snapshot_id!==payload.display_snapshot_id)return
   const out=$('step4-content');out.replaceChildren();out.dataset.snapshotId=payload.display_snapshot_id
   const e=payload.study_eligibility,v=payload.verification_view
   $('step4-eligibility').textContent=e.badge_label+' · '+e.reason_codes.join(' / ');$('step4-eligibility').dataset.mode=e.learning_mode
   $('step4-verification').textContent=(v.real_user_confirmed?'正式验收范围':'未绑定真实确认验收')+' · '+v.summary.required_verified+'/'+v.summary.required_total+' 必需项有匹配实证（截至所读版本）'
   if(pref.view==='artifacts'){
    out.append(el('h2','产物与核验 · 同一快照'))
    for(const a of payload.views.artifacts.items)linked(out,a.path+' · 观察到改动，不等于验证通过',a.source_refs||[],a.node_ids||[])
    const labels={verified:'已匹配实证',observed_only:'仅观察',stale:'验证过期',not_assessed:'尚未核验',unknown:'证据不足'}
    for(const c of payload.views.artifacts.criteria){
     const box=linked(out,c.text+' · '+(labels[c.status]||'证据不足'));box.append(el('p',c.status==='verified'?'匹配凭证仅覆盖此条款及文件版本':'尚缺适用且版本匹配的完整凭证'))
     if(c.receipt_refs?.length)box.append(el('small','正式凭证编号：'+c.receipt_refs.join(' / ')))
    }
    for(const i of payload.views.artifacts.unresolved_issues)linked(out,'未解观察：'+(i.diagnostic||(i.http||[]).join('/')),i.source_refs||[])
    if(out.children.length===1)out.append(el('p','此快照未记录产物或核验项；不表示任务已验收。'))
   }else if(pref.view==='pivots'){
    out.append(el('h2','排坑与拐点'),el('p',payload.views.pivots.notice))
    for(const p of payload.views.pivots.candidates){
     const box=linked(out,(p.kind==='ruled_out'?'已排除路线 '+p.node_id:p.from_id+' → '+p.node_id)+' · '+p.reason,p.evidence_refs,[p.node_id]);box.append(el('small','证据边界 '+p.before_cut+' → '+p.after_cut+' · 原因依据：'+p.reason_basis))
     const b=el('button','在树中钻入');b.onclick=()=>{setView('tree');focusNode(p.node_id)};box.append(b)
    }
    for(const d of payload.views.pivots.ruled_out_attempts)linked(out,'有排除证据：'+(d.reason||'已记录的排除观察'),d.evidence_refs)
    if(!payload.views.pivots.candidates.length&&!payload.views.pivots.ruled_out_attempts.length)out.append(el('p','没有可定位的拐点或排除证据，不补造路线。'))
   }
   terms()
  }
  function setView(v){if(views.includes(v)){pref.view=v;apply();render()}}
  $('step4-familiarity').onchange=e=>{if(familiarities.includes(e.target.value)){pref.familiarity=e.target.value;apply();terms();onPreferencesChange()}}
  $('step4-goal').onchange=e=>{if(goals.includes(e.target.value)){pref.goal_mode=e.target.value;apply();onPreferencesChange()}}
  $('step4-term-query').oninput=terms
  if($('step4-how'))$('step4-how').ontoggle=()=>{document.body.dataset.showHow=String($('step4-how').open)}
  for(const b of document.querySelectorAll('[data-reader-view]'))b.onclick=()=>setView(b.dataset.readerView)
  async function load(meta){
   const ticket=++serial;payload=null;$('step4-content').replaceChildren();$('step4-terms').replaceChildren();$('step4-verification').textContent=''
   $('step4-eligibility').textContent='正在核对所读快照，不沿用其他版本的资格。'
   try{
    const value=await api('/api/reader/step4/view?'+new URLSearchParams({id:meta.snapshot_id}))
    if(ticket!==serial||getState().displayed?.snapshot_id!==meta.snapshot_id)return
    if(value.display_snapshot_id!==meta.snapshot_id||value.through_seq!==meta.identity.semantic_seq)throw Error('step4_snapshot_mismatch')
    payload=value;render()
   }catch(e){if(ticket===serial)$('step4-eligibility').textContent='资格未知，仅过程浏览：'+e.message}
  }
  apply();return{load,setView,getPreferences:()=>({...pref}),getPayload:()=>payload}
 }
 scope.HumanloopStep4={mount}
})(globalThis)
