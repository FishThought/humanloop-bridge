import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
let checks=0
const ok=(v,m)=>{assert.ok(v,m);checks++}
class E{
 constructor(tag='div'){this.tagName=tag;this.children=[];this._text='';this.checked=false;this.disabled=false;this.hidden=false}
 append(...xs){this.children.push(...xs)}replaceChildren(...xs){this.children=[];this._text='';this.append(...xs)}
 set textContent(v){this._text=String(v);this.children=[]}get textContent(){return this._text+this.children.map(n=>n.textContent||'').join('')}
}
const flush=()=>new Promise(r=>setImmediate(r)),all=n=>[n,...n.children.flatMap(all)]
function fixture(trusted='source'){
 const nodes=new Map(),$=id=>{if(!nodes.has(id))nodes.set(id,new E());return nodes.get(id)},calls=[],actions=[],timers=[]
 const state={displayed:{snapshot_id:'s12'},selected:'A1',projection:{nodes:[{id:'A1'}]},locked:true,focus:'A1'},pref={familiarity:'novice',goal_mode:'supervise'}
 let job=null,unknown=false,resume=null,hold=false
 const verification={real_user_confirmed:false,summary:{required_total:1,required_verified:0}}
 const api=async(path,body)=>{
  calls.push({path,body})
  if(path.includes('/state?'))return{explainer_available:true,jobs:job?[job]:[]}
  if(path.endsWith('/context')){const value={context:{context_id:'ctx',purpose:body.purpose,identity:{through_seq:12},input_bytes:500}};if(hold)return new Promise(r=>resume=()=>r(value));return value}
  if(path.endsWith('/jobs')){if(unknown){unknown=false;throw Error('network_unknown')};job={job_id:'aj1',state:'succeeded',cache_hit:false,usage_attempts:[{attempt:1,missing_usage:true,usage:{total_tokens:null}}],result:{verification_reality:verification,plain_summary:'<img src=x onerror=bad()>',beats:[{node_id:'A1',evidence_refs:['E4:0'],observed_facts:'观察',model_claims:'自述',plain_interpretation:'解读',missing_evidence:'缺证'}],analogy:null}};return{job}}
  if(path.endsWith('/cancel')){job={...job,state:'cancelled_unknown_upstream',result:null};return{job}}
  throw Error(path)
 }
 const context={document:{getElementById:$,createElement:t=>new E(t)},crypto:{randomUUID:(()=>{let i=0;return()=>String(++i)})()},setInterval:f=>{timers.push(f);return timers.length},clearInterval(){},URLSearchParams,console}
 vm.createContext(context);vm.runInContext(fs.readFileSync('translator/reader_explainer.js','utf8'),context)
 const component=context.HumanloopExplainer.mount({api,getState:()=>state,getPreferences:()=>pref,trustedSource:trusted,focusNode:n=>actions.push(['node',n]),evidence:r=>actions.push(['ref',r])})
 return{$,calls,state,pref,component,actions,timers,setUnknown:()=>unknown=true,setHold:()=>hold=true,release:()=>resume(),setJob:v=>job=v}
}
const f=fixture();await flush()
ok(f.calls.every(c=>!c.body),'mount polls only, no model dispatch');ok(!f.$('storyline-explainer').disabled,'available trusted reader enables entry')
await f.$('storyline-explainer').onclick();ok(f.calls.at(-1).path.endsWith('/context'),'entry prepares only context');ok(!f.calls.some(c=>c.path.endsWith('/jobs')),'cost not yet confirmed')
ok(!f.$('explain-confirm').disabled&&f.$('explain-status').textContent.includes('确认后'),'confirmation shows frozen scope and cost')
const original=JSON.stringify(f.state);await f.$('explain-confirm').onclick()
ok(f.calls.filter(c=>c.path.endsWith('/jobs')).length===1,'explicit confirmation submits one job');ok(f.calls.find(c=>c.path.endsWith('/jobs')).body.confirm_additional_cost===true)
const text=f.$('explain-result').textContent
for(const label of ['验证实况','客观观察','原 Agent 自述','白话解读','缺证项','费用未知'])ok(text.includes(label),label)
ok(text.includes('<img src=x onerror=bad()>'),'malicious text is literal');ok(all(f.$('explain-result')).every(e=>e.tagName!=='img'),'no HTML execution')
ok(JSON.stringify(f.state)===original,'no lock/focus/snapshot change')
all(f.$('explain-result')).find(e=>e.tagName==='button'&&e.textContent==='定位 A1').onclick();ok(f.actions.at(-1)[1]==='A1')
all(f.$('explain-result')).find(e=>e.tagName==='button'&&e.textContent==='E4:0').onclick();ok(f.actions.at(-1)[1]==='E4:0')
f.pref.familiarity='expert';f.component.sync();ok(f.$('explain-result').textContent==='','preference invalidates old display')
await f.component.refresh();ok(f.$('explain-result').textContent==='','poll cannot restore mismatched preference result')
await f.$('evidence-explainer').onclick();const input=f.calls.at(-1).body;ok(input.node_id==='A1'&&!('raw' in input),'only IDs, no drawer text')
f.setUnknown();await f.$('explain-confirm').onclick();const first=f.calls.at(-1).body.request_id;ok(!f.$('explain-confirm').disabled,'unknown receipt offers explicit same-ID retry')
await f.$('explain-confirm').onclick();ok(f.calls.filter(c=>c.path.endsWith('/jobs')).at(-1).body.request_id===first,'network retry preserves request ID')
const before=f.calls.length;f.state.displayed={snapshot_id:'s14'};f.component.sync();ok(f.$('explain-result').textContent===''&&f.calls.length===before,'snapshot gesture invalidates without dispatch')
const late=fixture();await flush();late.setHold();const p=late.$('storyline-explainer').onclick();late.state.displayed={snapshot_id:'s14'};late.component.sync();late.release();await p;ok(late.$('explain-confirm').disabled,'late prepared context never enables wrong version')
const off=fixture(null);await flush();ok(off.calls.length===0&&off.$('storyline-explainer').disabled,'standalone does not contact model bridge')
ok(off.$('explain-status').textContent.includes('禁用'),'standalone reason explicit')
const source=fs.readFileSync('translator/reader_explainer.js','utf8'),app=fs.readFileSync('translator/reader_app.js','utf8')
ok(!source.includes('innerHTML'),'text-only rendering');ok(app.includes('HumanloopExplainer?.mount'),'actual reader wires module');ok(app.includes('explanations\\/(context|jobs|cancel)'),'POST allowlist narrow')
ok(!source.includes('study_guide'),'no study purpose')
console.log(JSON.stringify({checks,source:'DOM_fixture_not_browser',real_model_calls:0,worker_messages:0}))
