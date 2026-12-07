import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { createAssistantJobBridge } from '../lib/assistant-job-bridge.js'
let checks=0,calls=0,tool=false
const ok=v=>{assert.ok(v);checks++}
const directory=await fs.mkdtemp(path.join(os.tmpdir(),'hlb-review-bridge-'))
const ctx={llm:{async prepareCall(config,signal,configure){calls++;return{config:{...config,...configure({maxTokens:config.maxTokens},{})},stream(args){
 ok(args.tools.length===0);ok(args.messages[0].content[0].text.includes('reviewer'))
 return(async function*(){if(tool){yield{type:'tool-call',name:'edit'};return}yield{type:'text-delta',text:'{}'};yield{type:'finish',reason:{kind:'stop'}}})()
}}}}}
let bridge
try{
 bridge=await createAssistantJobBridge(ctx,{directory,resolveSelection:()=>({provider:'mock',model:'fixture'})})
 const d=bridge.descriptor
 async function req(p,b,headers={}){const r=await fetch(d.url+p,{method:b===undefined?'GET':'POST',headers:{Authorization:'Bearer '+d.token,'Content-Type':'application/json',...headers},...(b===undefined?{}:{body:JSON.stringify(b)})});return{status:r.status,body:await r.json()}}
 ok(Object.keys(d.templates).length===8);ok((await req('/v1/health')).body.purposes.length===8)
 const selection=(await req('/v1/host-selection?host_session_id=s')).body
 const c={schema_revision:1,context_id:'a'.repeat(64),purpose:'diff_review',review_kind:'advisory_review',identity:{},contract:{},architecture_card:null,matrix:{},diff:{},evidence_refs:[],criteria_ids:[],claim_ids:[],limitations:[]}
 const b={job_id:'b'.repeat(64),purpose:'diff_review',prompt_revision:'diff-review/v1',context:c,pinned_selection:selection,max_tokens:1536,timeout_ms:25000}
 ok((await req('/v1/jobs',{...b,messages:[]})).body.error==='INVALID_JOB_FIELDS')
 ok((await req('/v1/jobs',{...b,prompt_revision:'contract-draft/v1'})).body.error==='INVALID_JOB_CONTROLS')
 ok((await req('/v1/jobs',{...b,context:{...c,review_kind:'verified'}})).body.error==='INVALID_REVIEW_KIND')
 ok((await req('/v1/jobs',b,{Origin:'https://foreign.example'})).status===403)
 ok(calls===0);ok((await req('/v1/jobs',b)).status===202)
 await new Promise(r=>setTimeout(r,20));const done=(await req('/v1/jobs/'+b.job_id)).body
 ok(done.state==='succeeded');ok(done.result.receipt.prompt_sha===d.templates['diff-review/v1'].sha256)
 await req('/v1/jobs',b);ok(calls===1)
 const delivery={...b,job_id:'c'.repeat(64),purpose:'delivery_review',prompt_revision:'delivery-review/v1',context:{...c,purpose:'delivery_review'}}
 ok((await req('/v1/jobs',delivery)).status===202);await new Promise(r=>setTimeout(r,20));ok((await req('/v1/jobs/'+delivery.job_id)).body.result.receipt.purpose==='delivery_review')
 tool=true;const denied={...b,job_id:'d'.repeat(64)};await req('/v1/jobs',denied);await new Promise(r=>setTimeout(r,20));ok((await req('/v1/jobs/'+denied.job_id)).body.error==='UNEXPECTED_TOOL_OUTPUT')
}finally{if(bridge)await bridge.close();await fs.rm(directory,{recursive:true,force:true})}
console.log(JSON.stringify({checks,host:'mock',real_model_calls:0,real_tool_executions:0}))
