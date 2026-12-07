import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
let checks=0
const ok=(v,m)=>{assert.ok(v,m);checks++},all=n=>[n,...n.children.flatMap(all)],flush=()=>new Promise(r=>setImmediate(r))
class E{constructor(tag='div'){this.tagName=tag;this.children=[];this.dataset={};this._text='';this.value='';this.disabled=false;this.hidden=false}append(...xs){this.children.push(...xs)}replaceChildren(...xs){this.children=[];this._text='';this.append(...xs)}set textContent(v){this._text=String(v);this.children=[]}get textContent(){return this._text+this.children.map(x=>x.textContent||'').join('')}}
function fixture(trusted='source'){
 const nodes=new Map(),$=id=>{if(!nodes.has(id))nodes.set(id,new E());return nodes.get(id)},calls=[],actions=[],state={displayed:{snapshot_id:'s12'},locked:true,focus:'A1'}
 const frame=(title,seq)=>({through_seq:seq,nodes:[{node:{node_id:'A1',title,outcome_line:'观察',outcome_basis:'model_self_report',evidence_refs:['E2:0']}}]})
 let session={session_id:'study1',display_snapshot_id:'s12',familiarity:'novice',state:'predicting',stale:false,before_cut:3,before:frame('BEFORE_ONLY',3),question:'先核对什么？',notice:'非唯一答案',followups_used:0,max_followups:2,elapsed_seconds:0}
 const api=async(p,b)=>{calls.push({p,b});if(p.includes('/candidates?'))return{eligible:true,candidates:[{pivot_id:'pivot1',prefix_cut:3}],reason_codes:[]}
  if(p.includes('/sessions?'))return{sessions:[]};if(p.endsWith('/sessions'))return{...session}
  if(p.includes('/state?'))return{...session}
  if(p.endsWith('/predict')||p.endsWith('/reveal')){session={...session,state:'comparing',after_cut:5,after:frame('AFTER_SECRET_<img>',5),recorded_transition:{reason:'改查线索',reason_basis:'model_self_report'},turns:p.endsWith('/predict')?[{kind:'prediction',text:b.prediction}]:[{kind:'skipped'}],jobs:[],pitfall_notice:'无排除证据不定死路'};return{};}
  if(p.endsWith('/jobs')){if(b.purpose==='study_guide_followup')session.followups_used++;return{job:{job_id:'j1'}}}
  if(p.endsWith('/delete'))return{local_records_deleted:true};if(p.endsWith('/cancel'))return{};throw Error(p)}
 const body=new E(),context={document:{body,getElementById:$,createElement:t=>new E(t)},crypto:{randomUUID:(()=>{let n=0;return()=>String(++n)})()},setInterval(){return 1},clearInterval(){},URLSearchParams}
 vm.createContext(context);vm.runInContext(fs.readFileSync('translator/reader_study.js','utf8'),context)
 const component=context.HumanloopStudy.mount({api,getState:()=>state,getPreferences:()=>({familiarity:'novice'}),trustedSource:trusted,focusNode:n=>actions.push(n),evidence:r=>actions.push(r)})
 return{$,calls,state,body,component,setSession:s=>session=s,getSession:()=>session,actions}
}
const f=fixture();await flush();ok(f.calls.every(c=>!c.b),'mount never submits model job');ok(!f.$('study-open').disabled)
await f.$('study-open').onclick();ok(!f.calls.some(c=>c.p.endsWith('/sessions')&&c.b),'entry does not create until choosing a pivot')
await all(f.$('study-content')).find(x=>x.tagName==='button').onclick()
ok(f.body.dataset.studyPredicting==='true','predicting masks other future-reading surfaces');ok(f.$('study-content').textContent.includes('BEFORE_ONLY'))
ok(!f.$('study-content').textContent.includes('AFTER_SECRET'),'no hidden answer in DOM');ok(f.$('study-generate').hidden,'no cost action before prediction')
ok(!f.calls.some(c=>c.p.endsWith('/jobs')),'start is zero-model')
f.$('study-prediction').value='我的独立预测';const original=JSON.stringify(f.state);await f.$('study-predict').onclick()
ok(f.body.dataset.studyPredicting==='false');ok(f.$('study-content').textContent.includes('我的独立预测'),'left column immutable prediction')
ok(f.$('study-content').textContent.includes('AFTER_SECRET_<img>'),'right column actual observation');ok(all(f.$('study-content')).every(x=>x.tagName!=='img'),'text is not HTML')
ok(f.$('study-content').textContent.includes('不是反事实或唯一最优证明'),'no unique-route grading')
ok(JSON.stringify(f.state)===original,'POE does not change lock/focus/snapshot')
ok(!f.calls.some(c=>c.p.endsWith('/jobs')),'prediction and reveal do not dispatch')
await f.$('study-generate').onclick();let sent=f.calls.find(c=>c.p.endsWith('/jobs')).b;ok(sent.confirm_additional_cost===true&&sent.learner_turn===null,'explicit fee button only')
f.$('study-learner-turn').value='我想检查这个假设';await f.$('study-followup').onclick();await f.$('study-followup').onclick()
ok(f.getSession().followups_used===2&&f.$('study-followup').hidden,'two rounds close the UI');ok(f.$('study-content').textContent.includes('两轮硬上限'))
ok(f.calls.filter(c=>c.p.endsWith('/jobs')).length===3,'no automatic next-round jobs')
const set={...f.getSession(),jobs:[{job_id:'active',purpose:'study_guide_followup',state:'running',usage_attempts:[{attempt:1,missing_usage:true}]}]};f.setSession(set);await f.component.refresh()
ok(!f.$('study-cancel').disabled);ok(f.$('study-content').textContent.includes('费用未知'),'missing usage never zero')
await f.$('study-cancel').onclick();ok(f.calls.at(-2).p.endsWith('/cancel'),'cancellation explicit')
await f.$('study-delete').onclick();ok(f.$('study-content').textContent==='');ok(f.$('study-status').textContent.includes('不能撤回'),'deletion is not upstream retraction')
ok(f.body.dataset.studyPredicting==='false');ok(JSON.stringify(f.state)===original)
const off=fixture(null);await flush();ok(off.calls.length===0&&off.$('study-open').disabled,'standalone disabled without a read-only learning service')
const code=fs.readFileSync('translator/reader_study.js','utf8'),app=fs.readFileSync('translator/reader_app.js','utf8'),css=fs.readFileSync('translator/reader.css','utf8')
ok(!code.includes('innerHTML')&&!code.includes('outerHTML'),'safe rendering');ok(app.includes('HumanloopStudy?.mount'),'main reader actually wired');ok(css.includes('data-study-predicting'),'mask style included')
ok(!css.includes('data-study-predicting="true"] #risk-banner'),'risk banner never muted')
console.log(JSON.stringify({checks,source:'DOM_fixture_not_browser',real_model_calls:0,worker_messages:0}))
