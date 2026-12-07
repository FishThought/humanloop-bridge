import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { createAssistantJobBridge } from '../lib/assistant-job-bridge.js'
let checks=0,calls=0,mode='good'
const ok=v=>{assert.ok(v);checks++}
const directory=await fs.mkdtemp(path.join(os.tmpdir(),'hlb-guidance-bridge-'))
const ctx={llm:{async prepareCall(config,signal,configure){calls++;return{config:{...config,...configure({maxTokens:config.maxTokens},{})},stream(args){
 ok(args.tools.length===0)
 const content=args.messages[0].content[0].text
 ok(content.includes('read-only advisory previewer'))
 return(async function*(){if(mode==='tool'){yield{type:'tool-call',name:'edit'};return}yield{type:'text-delta',text:'{}'};yield{type:'usage',usage:{inputTokens:1,outputTokens:1,totalTokens:2}};yield{type:'finish',reason:{kind:'stop'}}})()
}}}}}
let bridge
try{
 bridge=await createAssistantJobBridge(ctx,{directory,resolveSelection:()=>({provider:'fixture',model:'mock'})})
 const d=bridge.descriptor
 const request=async(p,b,headers={})=>{const r=await fetch(d.url+p,{method:b===undefined?'GET':'POST',headers:{Authorization:'Bearer '+d.token,'Content-Type':'application/json',...headers},...(b===undefined?{}:{body:JSON.stringify(b)})});return{status:r.status,body:await r.json()}}
 ok(d.templates['guidance-preview/v1'].sha256.length===64)
 ok((await request('/v1/health')).body.purposes.includes('guidance_preview'))
 const selected=(await request('/v1/host-selection?host_session_id=s')).body
 const c={schema_revision:1,simulation_kind:'advisory_preview',identity:{task_id:'t',run_id:'r',epoch:1},guidance:'test',contract:{},history:{},workspace:{},known_paths:[],evidence_refs:[],context_id:'a'.repeat(64)}
 const b={job_id:'b'.repeat(64),purpose:'guidance_preview',prompt_revision:'guidance-preview/v1',context:c,pinned_selection:selected,max_tokens:1536,timeout_ms:25000}
 ok((await request('/v1/jobs',{...b,prompt_revision:'contract-draft/v1'})).body.error==='INVALID_JOB_CONTROLS')
 ok((await request('/v1/jobs',{...b,context:{...c,messages:[]}})).body.error==='INVALID_CONTEXT')
 ok((await request('/v1/jobs',{...b,context:{...c,simulation_kind:'execution'}})).body.error==='INVALID_SIMULATION_KIND')
 ok((await request('/v1/jobs',b,{Origin:'https://foreign.example'})).status===403)
 ok(calls===0)
 ok((await request('/v1/jobs',b)).status===202)
 await new Promise(r=>setTimeout(r,20))
 const done=(await request('/v1/jobs/'+b.job_id)).body;ok(done.state==='succeeded');ok(done.result.receipt.purpose==='guidance_preview')
 ok(done.result.receipt.prompt_sha===d.templates['guidance-preview/v1'].sha256)
 await request('/v1/jobs',b);ok(calls===1)
 mode='tool';const tool={...b,job_id:'c'.repeat(64)};await request('/v1/jobs',tool)
 await new Promise(r=>setTimeout(r,20));ok((await request('/v1/jobs/'+tool.job_id)).body.error==='UNEXPECTED_TOOL_OUTPUT')
 ok((await request('/v1/jobs',{...b,job_id:'d'.repeat(64),purpose:'delivery_review'})).body.error==='INVALID_JOB_CONTROLS')
}finally{if(bridge)await bridge.close();await fs.rm(directory,{recursive:true,force:true})}
console.log(JSON.stringify({checks,host:'mock',real_model_calls:0,real_tool_executions:0}))
