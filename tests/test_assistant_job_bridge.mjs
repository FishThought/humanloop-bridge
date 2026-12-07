import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { createAssistantJobBridge } from '../lib/assistant-job-bridge.js'
let checks=0,calls=0,mode='good'
const ok=v=>{assert.ok(v);checks++}
const tmp=await fs.mkdtemp(path.join(os.tmpdir(),'hlb-assistant-test-'))
const ctx={llm:{async prepareCall(config,signal,configure){calls++;return {config:{...config,...configure({maxTokens:config.maxTokens},{})},
 stream(args){assert.deepEqual(args.tools,[]);return (async function*(){
  if(mode==='tool'){yield{type:'tool-call',name:'write'};return}
  if(mode==='wait')await new Promise(r=>setTimeout(r,150))
  yield{type:'text-delta',text:'{}'};yield{type:'finish',reason:{kind:'stop'}}
 })()}}}}}
let bridge
try {
 bridge=await createAssistantJobBridge(ctx,{directory:tmp,resolveSelection:()=>({provider:'mock',model:'fixture'})})
 const d=bridge.descriptor
 async function req(p,b,extra={}){const r=await fetch(d.url+p,{method:b===undefined?'GET':'POST',headers:{Authorization:'Bearer '+d.token,'Content-Type':'application/json',...extra},...(b===undefined?{}:{body:JSON.stringify(b)})});return {status:r.status,body:await r.json()}}
 ok((await req('/v1/health',undefined,{Origin:'https://untrusted.example'})).status===403)
 ok((await req('/v1/health',undefined,{Authorization:'Bearer wrong'})).status===403)
 const health=await req('/v1/health');ok(health.body.prompt_sha.length===64)
 const selection=(await req('/v1/host-selection?host_session_id=s')).body
 const context={identity:{task_id:'t',run_id:'r',epoch:1},objective:'fixture',plan:[],contract:{},known_paths:[],evidence_refs:[],clarifications:[],source_completeness:'fixture',context_id:'a'.repeat(64)}
 const body={job_id:'b'.repeat(64),purpose:'contract_draft',prompt_revision:'contract-draft/v1',context,pinned_selection:selection,max_tokens:1536,timeout_ms:25000}
 ok((await req('/v1/jobs',{...body,messages:[]})).body.error==='INVALID_JOB_FIELDS')
 ok((await req('/v1/jobs',{...body,purpose:'diff_review'})).body.error==='INVALID_JOB_CONTROLS')
 ok((await req('/v1/jobs',{...body,pinned_selection:{provider:'other'}})).body.error==='UNBOUND_SELECTION')
 ok((await req('/v1/jobs',body)).status===202)
 await new Promise(r=>setTimeout(r,30))
 const done=await req('/v1/jobs/'+body.job_id);ok(done.body.state==='succeeded')
 ok((await req('/v1/jobs',body)).status===200);ok(calls===1)
 ok((await req('/v1/jobs',{...body,context:{...context,objective:'changed'}})).status===409)
 ok((await req('/v1/jobs/'+body.job_id+'/cancel',{})).body.state==='succeeded')
 mode='tool';const bad={...body,job_id:'c'.repeat(64)};await req('/v1/jobs',bad)
 await new Promise(r=>setTimeout(r,20));ok((await req('/v1/jobs/'+bad.job_id)).body.error==='UNEXPECTED_TOOL_OUTPUT')
 mode='wait';const cancel={...body,job_id:'d'.repeat(64)};await req('/v1/jobs',cancel)
 const cancelled=await req('/v1/jobs/'+cancel.job_id+'/cancel',{});ok(['cancel_requested','cancelled_unknown_upstream'].includes(cancelled.body.state))
 await new Promise(r=>setTimeout(r,30));ok((await req('/v1/jobs/'+cancel.job_id)).body.state==='cancelled_unknown_upstream')
} finally {if(bridge)await bridge.close();await fs.rm(tmp,{recursive:true,force:true})}
console.log(JSON.stringify({checks,host:'mock',real_model_calls:0}))
