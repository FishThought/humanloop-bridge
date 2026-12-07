import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import {createHash} from 'node:crypto'
import {createAssistantJobBridge} from '../lib/assistant-job-bridge.js'
let checks=0,calls=0,tool=false
const ok=v=>{assert.ok(v);checks++},directory=await fs.mkdtemp(path.join(os.tmpdir(),'hlb-explanation-'))
const ctx={llm:{async prepareCall(config,signal,configure){calls++;return{config:{...config,...configure({}, {})},stream(args){ok(args.tools.length===0);return(async function*(){if(tool){yield{type:'tool-call',name:'edit'};return}yield{type:'text-delta',text:'{}'};yield{type:'finish',reason:{kind:'stop'}}})()}}}}}
let bridge
try{
 bridge=await createAssistantJobBridge(ctx,{directory,resolveSelection:()=>({provider:'mock',model:'fixture'})});const d=bridge.descriptor
 const req=async(p,b,headers={})=>{const r=await fetch(d.url+p,{method:b?'POST':'GET',headers:{Authorization:'Bearer '+d.token,'Content-Type':'application/json',...headers},body:b?JSON.stringify(b):undefined});return{status:r.status,body:await r.json()}}
 const health=(await req('/v1/health')).body
 for(const p of ['contract_draft','guidance_preview','diff_review','delivery_review','storyline_explain','evidence_explain'])ok(health.purposes.includes(p))
 for(const [revision,file] of [['storyline-explain/v1','storyline-explain-v1.txt'],['evidence-explain/v1','evidence-explain-v1.txt']])ok(d.templates[revision].sha256===createHash('sha256').update(await fs.readFile('assistant/'+file)).digest('hex'))
 const selection=(await req('/v1/host-selection?host_session_id=s')).body
 const context={schema_revision:1,explanation_kind:'advisory_explanation',purpose:'storyline_explain',identity:{},preferences:{},goal:'目标',nodes:[],evidence_summaries:[],allowed_node_ids:[],allowed_evidence_refs:[],node_evidence:{},verification_view:{},glossary_revision:'v1',raw_tape_not_mounted:true,truncation_summary:{},limitations:[],context_id:'a'.repeat(64)}
 const b={job_id:'b'.repeat(64),purpose:'storyline_explain',prompt_revision:'storyline-explain/v1',context,pinned_selection:selection,max_tokens:1536,timeout_ms:25000}
 ok((await req('/v1/jobs',b,{Origin:'http://evil.example'})).status===403)
 ok((await req('/v1/jobs',b,{Authorization:'Bearer invalid'})).status===403)
 ok((await req('/v1/jobs',{...b,messages:[]})).body.error==='INVALID_JOB_FIELDS')
 ok((await req('/v1/jobs',{...b,prompt_revision:'contract-draft/v1'})).body.error==='INVALID_JOB_CONTROLS')
 ok((await req('/v1/jobs',{...b,context:{...context,raw:'private'}})).body.error==='INVALID_CONTEXT')
 ok((await req('/v1/jobs',{...b,context:{...context,goal:'x'.repeat(25000)}})).body.error==='INVALID_CONTEXT')
 ok((await req('/v1/jobs',{...b,purpose:'study_guide_generate'})).body.error==='INVALID_JOB_CONTROLS');ok(calls===0)
 for(const [i,purpose,revision] of [['b','storyline_explain','storyline-explain/v1'],['c','evidence_explain','evidence-explain/v1']]){
  ok((await req('/v1/jobs',{...b,job_id:i.repeat(64),purpose,prompt_revision:revision,context:{...context,purpose}})).status===202)
  await new Promise(r=>setTimeout(r,25));const done=(await req('/v1/jobs/'+i.repeat(64))).body;ok(done.state==='succeeded');ok(done.result.receipt.purpose===purpose)
 }
 tool=true;await req('/v1/jobs',{...b,job_id:'d'.repeat(64)});await new Promise(r=>setTimeout(r,25));ok((await req('/v1/jobs/'+'d'.repeat(64))).body.error==='UNEXPECTED_TOOL_OUTPUT')
}finally{if(bridge)await bridge.close();await fs.rm(directory,{recursive:true,force:true})}
console.log(JSON.stringify({checks,host:'mock',real_model_calls:0,real_tool_executions:0}))
