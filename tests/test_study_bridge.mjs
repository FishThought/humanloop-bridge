import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'
import {createHash} from 'node:crypto'
import {createAssistantJobBridge} from '../lib/assistant-job-bridge.js'
let checks=0,calls=0,tool=false
const ok=v=>{assert.ok(v);checks++},directory=await fs.mkdtemp(path.join(os.tmpdir(),'hlb-study-'))
const ctx={llm:{async prepareCall(config,signal,configure){calls++;return{config:{...config,...configure({}, {})},stream(args){ok(args.tools.length===0);return(async function*(){if(tool){yield{type:'tool-call',name:'edit'};return}yield{type:'text-delta',text:'{}'};yield{type:'finish',reason:{kind:'stop'}}})()}}}}}
let bridge
try{
 bridge=await createAssistantJobBridge(ctx,{directory,resolveSelection:()=>({provider:'mock',model:'fixture'})});const d=bridge.descriptor
 const req=async(p,b,headers={})=>{const r=await fetch(d.url+p,{method:b?'POST':'GET',headers:{Authorization:'Bearer '+d.token,'Content-Type':'application/json',...headers},body:b?JSON.stringify(b):undefined});return{status:r.status,body:await r.json()}}
 const health=(await req('/v1/health')).body;ok(health.purposes.length===8)
 for(const [revision,file] of [['study-guide-generate/v1','study-guide-generate-v1.txt'],['study-guide-followup/v1','study-guide-followup-v1.txt']])ok(d.templates[revision].sha256===createHash('sha256').update(await fs.readFile('assistant/'+file)).digest('hex'))
 const pinned=(await req('/v1/host-selection?host_session_id=registered')).body
 const c={schema_revision:1,study_kind:'post_observation_practice',purpose:'study_guide_generate',identity:{},before_cut:3,after_cut:5,before:{},after:{},recorded_transition:{},familiarity:'novice',prediction:'已预测',learner_turn:null,round:0,prior_dialogue:[],verification_view:{},notice:'非唯一答案',node_evidence:{},context_id:'a'.repeat(64)}
 const b={job_id:'b'.repeat(64),purpose:'study_guide_generate',prompt_revision:'study-guide-generate/v1',context:c,pinned_selection:pinned,max_tokens:1536,timeout_ms:25000}
 ok((await req('/v1/jobs',b,{Origin:'http://foreign.example'})).status===403)
 ok((await req('/v1/jobs',b,{Authorization:'Bearer wrong'})).status===403)
 ok((await req('/v1/jobs',{...b,messages:[]})).body.error==='INVALID_JOB_FIELDS')
 ok((await req('/v1/jobs',{...b,prompt_revision:'storyline-explain/v1'})).body.error==='INVALID_JOB_CONTROLS')
 for(const extra of [{study_kind:'before_prediction'},{round:3},{before_cut:5},{purpose:'contract_draft'}])ok((await req('/v1/jobs',{...b,context:{...c,...extra}})).body.error==='INVALID_STUDY_KIND')
 ok((await req('/v1/jobs',{...b,context:{...c,raw:'private'}})).body.error==='INVALID_CONTEXT');ok(calls===0)
 ok((await req('/v1/jobs',b)).status===202);await new Promise(r=>setTimeout(r,25));ok((await req('/v1/jobs/'+b.job_id)).body.state==='succeeded')
 await req('/v1/jobs',b);ok(calls===1)
 const follow={...b,job_id:'c'.repeat(64),purpose:'study_guide_followup',prompt_revision:'study-guide-followup/v1',context:{...c,purpose:'study_guide_followup',round:2,learner_turn:'回答'}}
 ok((await req('/v1/jobs',follow)).status===202);await new Promise(r=>setTimeout(r,25));ok((await req('/v1/jobs/'+follow.job_id)).body.result.receipt.purpose==='study_guide_followup')
 tool=true;await req('/v1/jobs',{...b,job_id:'d'.repeat(64)});await new Promise(r=>setTimeout(r,25));ok((await req('/v1/jobs/'+'d'.repeat(64))).body.error==='UNEXPECTED_TOOL_OUTPUT')
}finally{if(bridge)await bridge.close();await fs.rm(directory,{recursive:true,force:true})}
console.log(JSON.stringify({checks,host:'mock',real_model_calls:0,real_tool_executions:0}))
