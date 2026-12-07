import assert from 'node:assert/strict'
import {createHostRuntime} from '../lib/host-runtime.js'
const [port,workspace]=process.argv.slice(2),base='http://127.0.0.1:'+port
const hooks={},effects=[],live=[],messages=[],ticks=[]
const original=globalThis.setInterval
globalThis.setInterval=(fn,ms,...args)=>ms===5000?(ticks.push(fn),{unref(){}}):original(fn,ms,...args)
let rejectPrompt=true,checks=0
const agent={status:'idle',session:{id:'chat-A',cwd:workspace},ctx:{systemPrompt:{section(){if(rejectPrompt)throw Error('fixture prompt not ready');return()=>{}},context(){return()=>{}}}},followup(m){messages.push(m)}}
const ctx={on(k,f){hooks[k]=f},effect(f){effects.push(f)},inject(deps,f){if(deps.includes('agents'))f({agents:{list:()=>live},effect(g){effects.push(g)}})}}
createHostRuntime(ctx,{host:'127.0.0.1',port:Number(port),token:()=>null})
globalThis.setInterval=original
const json=async(path,body)=>{const r=await fetch(base+path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});assert.ok(r.ok,await r.clone().text());return r.json()}
const wait=async(test)=>{for(let i=0;i<100;i++){if(await test())return;await new Promise(r=>setTimeout(r,20))}throw Error('fixture wait timeout')}
try{
 live.push(agent);ticks[0]() // no agent/created event: recover from current live list
 let host
 await wait(async()=>{host=(await json('/api/hosts')).hosts.find(h=>h.external_session_id==='chat-A');return host?.applied_revision===0})
 checks++
 const task=await json('/api/tasks',{host_key:host.host_key,title:'reconnect',objective:'fixture goal',request_id:'reconnect-create',expected_binding_revision:host.binding_revision,activate:true,launch:true})
 await new Promise(r=>setTimeout(r,70));assert.equal(messages.length,0);checks++
 rejectPrompt=false;ticks[0]()
 await wait(async()=>messages.length===1)
 assert.equal(messages[0].content[0].text,'fixture goal');checks++
 for(let i=0;i<3;i++){ticks[0]();await new Promise(r=>setTimeout(r,30))}
 assert.equal(messages.length,1);checks++
 const binding=await json('/api/hosts/'+host.host_key+'/binding')
 assert.equal(binding.host.applied_revision,binding.host.binding_revision);checks++
 const unseen={status:'idle',session:{id:'status-only',cwd:workspace}}
 hooks['agent/status']({agent:unseen})
 await wait(async()=>(await json('/api/hosts')).hosts.some(h=>h.external_session_id==='status-only'&&h.connected_at));checks++
 console.log(JSON.stringify({checks,model_calls:0,source:'mock_agents_real_temporary_server',archived_sessions_loaded:0}))
}finally{for(const f of effects){const d=f();if(typeof d==='function')d()}await new Promise(r=>setTimeout(r,60))}
