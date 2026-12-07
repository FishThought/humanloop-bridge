import http from 'node:http'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { randomBytes, randomUUID, createHash, timingSafeEqual } from 'node:crypto'
import { callNativeTranslator } from './translator-native-call.js'
import { readHostSelection, startupErrorCode } from './translator-lab-bridge.js'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const canonical = v => v === null || typeof v !== 'object' ? JSON.stringify(v) : Array.isArray(v) ? '['+v.map(canonical).join(',')+']' : '{'+Object.keys(v).sort().map(k=>JSON.stringify(k)+':'+canonical(v[k])).join(',')+'}'
const hash = v => createHash('sha256').update(canonical(v)).digest('hex')
const fail = code => Object.assign(new Error(code), { code })
const purposes = ['contract_draft','guidance_preview','delivery_review','diff_review','storyline_explain','evidence_explain','study_guide_generate','study_guide_followup']
const fields = (v,allowed,required=allowed) => v && typeof v==='object' && !Array.isArray(v) && Object.keys(v).every(k=>allowed.includes(k)) && required.every(k=>k in v)

export async function createAssistantJobBridge(ctx,{directory,resolveSelection,maxJobs=256}={}) {
 if (!path.isAbsolute(directory||'') || !ctx?.llm?.prepareCall || typeof resolveSelection!=='function') throw fail('ASSISTANT_SERVICES_REQUIRED')
 const registry=JSON.parse(await fs.readFile(path.join(root,'assistant/templates.json'),'utf8'))
 const templates=new Map()
 for(const [revision,purpose,file] of [['contract-draft/v1','contract_draft','contract-draft-v1.txt'],['guidance-preview/v1','guidance_preview','guidance-preview-v1.txt'],['diff-review/v1','diff_review','diff-review-v1.txt'],['delivery-review/v1','delivery_review','delivery-review-v1.txt'],['storyline-explain/v1','storyline_explain','storyline-explain-v1.txt'],['evidence-explain/v1','evidence_explain','evidence-explain-v1.txt'],['study-guide-generate/v1','study_guide_generate','study-guide-generate-v1.txt'],['study-guide-followup/v1','study_guide_followup','study-guide-followup-v1.txt']]) {
  const systemText=await fs.readFile(path.join(root,'assistant',file),'utf8'),sha=createHash('sha256').update(systemText).digest('hex')
  if(registry[revision]?.purpose!==purpose || registry[revision].sha256!==sha)throw fail('ASSISTANT_TEMPLATE_MISMATCH')
  templates.set(revision,{systemText,sha256:sha,purpose})
 }
 const sha=templates.get('contract-draft/v1').sha256
 const token=randomBytes(32).toString('hex'),instance=randomUUID(),jobs=new Map(),bindings=new Map(),queue=[]
 let authority,active=null,disposed=false
 const reply=(res,status,b)=>{res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(b))}
 const pub=j=>({job_id:j.id,state:j.state,...(j.result?{result:j.result}:{}),...(j.error?{error:j.error,receipt:j.receipt||null}:{})})
 function pump() {
  if (active || disposed) return
  let job
  while ((job=queue.shift()) && job.state!=='queued') {}
  if (!job) return
  active=job;job.state='running'
  const b=job.body
  const template=templates.get(b.prompt_revision)
  callNativeTranslator(ctx,{selection:b.pinned_selection,systemText:template.systemText,userText:canonical({input:b.context,...(b.repair_context?{repair_context:b.repair_context}:{})}),
   maxTokens:1536,timeoutMs:25000,maxTextBytes:16384,maxInputBytes:40000,signal:job.controller.signal})
   .then(result=>{result.receipt.purpose=b.purpose;result.receipt.prompt_sha=template.sha256;job.result=result;job.state=job.controller.signal.aborted?'cancelled_unknown_upstream':'succeeded'})
   .catch(e=>{job.error=/^[A-Z0-9_]+$/.test(e.code||'')?e.code:'NATIVE_CALL_FAILED';job.receipt=e.receipt;job.state=job.controller.signal.aborted?'cancelled_unknown_upstream':'failed'})
   .finally(()=>{active=null;pump()})
 }
 const server=http.createServer(async(req,res)=>{
  try {
   const got=Buffer.from(req.headers.authorization||''),want=Buffer.from('Bearer '+token)
   if (req.headers.host!==authority || req.headers.origin || got.length!==want.length || !timingSafeEqual(got,want)) return reply(res,403,{error:'FORBIDDEN'})
   const url=new URL(req.url,'http://'+authority)
   if (req.method==='GET' && url.pathname==='/v1/health') return reply(res,200,{instance_id:instance,purposes, prompt_revision:'contract-draft/v1',prompt_sha:sha,templates:Object.fromEntries([...templates].map(([k,v])=>[k,{purpose:v.purpose,sha256:v.sha256}]))})
   if (req.method==='GET' && url.pathname==='/v1/host-selection') {
    const sid=url.searchParams.get('host_session_id')
    if (!sid || sid.length>256) throw fail('HOST_SESSION_ID_REQUIRED')
    const selection=await resolveSelection(sid)
    if (!selection || !['provider','model'].every(k=>typeof selection[k]==='string' && selection[k])) throw fail('HOST_SELECTION_UNAVAILABLE')
    if (bindings.size>=64) bindings.delete(bindings.keys().next().value)
    const pinned={host_session_id:sid,provider:selection.provider,model:selection.model,...(selection.reasoningEffort!==undefined?{reasoningEffort:selection.reasoningEffort}:{}),selection_binding_id:randomUUID()}
    bindings.set(pinned.selection_binding_id,pinned);return reply(res,200,pinned)
   }
   const match=url.pathname.match(/^\/v1\/jobs\/([0-9a-f]{64})(\/cancel)?$/)
   if (match) {
    const j=jobs.get(match[1]);if(!j)return reply(res,404,{error:'UNKNOWN_JOB'})
    if(req.method==='GET' && !match[2])return reply(res,200,pub(j))
    if(req.method==='POST' && match[2]) {
     if (['queued','running','cancel_requested'].includes(j.state)) {j.controller.abort();j.state=j===active?'cancel_requested':'cancelled_unknown_upstream'}
     return reply(res,200,pub(j))
    }
   }
   if(req.method!=='POST' || url.pathname!=='/v1/jobs')return reply(res,404,{error:'UNKNOWN_ENDPOINT'})
   if(req.headers['content-type']!=='application/json')throw fail('JSON_REQUIRED')
   let n=0;const chunks=[]
   for await(const c of req) {n+=c.length;if(n>40000)throw fail('BODY_LIMIT');chunks.push(c)}
   const b=JSON.parse(Buffer.concat(chunks).toString('utf8'))
   const required=['job_id','purpose','prompt_revision','context','pinned_selection','max_tokens','timeout_ms']
   if(!fields(b,[...required,'repair_context'],required) || !/^[a-f0-9]{64}$/.test(b.job_id))throw fail('INVALID_JOB_FIELDS')
   if(!purposes.includes(b.purpose))throw fail('PURPOSE_UNKNOWN')
   if(templates.get(b.prompt_revision)?.purpose!==b.purpose || b.max_tokens!==1536 || b.timeout_ms!==25000)throw fail('INVALID_JOB_CONTROLS')
   const explanation=['storyline_explain','evidence_explain'].includes(b.purpose)
   const study=['study_guide_generate','study_guide_followup'].includes(b.purpose)
   const contextFields=study?['schema_revision','study_kind','purpose','identity','before_cut','after_cut','before','after','recorded_transition','familiarity','prediction','learner_turn','round','prior_dialogue','verification_view','notice','node_evidence','context_id']:explanation?['schema_revision','explanation_kind','purpose','identity','preferences','goal','nodes','evidence_summaries','allowed_node_ids','allowed_evidence_refs','node_evidence','verification_view','glossary_revision','raw_tape_not_mounted','truncation_summary','limitations','context_id']:b.purpose==='contract_draft'?['identity','objective','plan','contract','known_paths','evidence_refs','clarifications','source_completeness','context_id']:b.purpose==='guidance_preview'?['schema_revision','simulation_kind','identity','guidance','contract','history','workspace','known_paths','evidence_refs','context_id']:['schema_revision','review_kind','purpose','identity','contract','architecture_card','matrix','diff','evidence_refs','criteria_ids','claim_ids','limitations','context_id']
   if(!fields(b.context,contextFields) || Buffer.byteLength(canonical(b.context))>(explanation||study?24576:32768) || !/^[a-f0-9]{64}$/.test(b.context.context_id))throw fail('INVALID_CONTEXT')
   if(study && (b.context.study_kind!=='post_observation_practice'||b.context.purpose!==b.purpose||!Number.isInteger(b.context.before_cut)||!Number.isInteger(b.context.after_cut)||b.context.before_cut>=b.context.after_cut||!Number.isInteger(b.context.round)|| (b.purpose==='study_guide_generate'?b.context.round!==0:b.context.round<1||b.context.round>2)))throw fail('INVALID_STUDY_KIND')
   if(explanation && (b.context.explanation_kind!=='advisory_explanation' || b.context.purpose!==b.purpose))throw fail('INVALID_EXPLANATION_KIND')
   if(b.purpose==='guidance_preview' && b.context.simulation_kind!=='advisory_preview')throw fail('INVALID_SIMULATION_KIND')
   if(['diff_review','delivery_review'].includes(b.purpose) && (b.context.review_kind!=='advisory_review'||b.context.purpose!==b.purpose))throw fail('INVALID_REVIEW_KIND')
   if(b.repair_context!==undefined && (typeof b.repair_context!=='string' || Buffer.byteLength(b.repair_context)>2048))throw fail('REPAIR_LIMIT')
   const pinned=bindings.get(b.pinned_selection?.selection_binding_id)
   if(!pinned || canonical(pinned)!==canonical(b.pinned_selection))throw fail('UNBOUND_SELECTION')
   const old=jobs.get(b.job_id),fingerprint=hash(b)
   if(old)return reply(res,old.fingerprint===fingerprint?200:409,old.fingerprint===fingerprint?pub(old):{error:'JOB_ID_CONFLICT'})
   if(jobs.size>=maxJobs || queue.filter(j=>j.state==='queued').length>=4)return reply(res,429,{error:'JOB_CAPACITY'})
   const j={id:b.job_id,body:b,fingerprint,state:'queued',controller:new AbortController()}
   jobs.set(j.id,j);queue.push(j);pump();reply(res,202,pub(j))
  } catch(e) {if(!res.headersSent)reply(res,400,{error:/^[A-Z0-9_]+$/.test(e.code||'')?e.code:'INVALID_REQUEST'})}
 })
 server.requestTimeout=10000;server.headersTimeout=10000
 await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve)})
 authority='127.0.0.1:'+server.address().port
 const descriptor={url:'http://'+authority,token,instance_id:instance,pid:process.pid,prompt_revision:'contract-draft/v1',prompt_sha:sha,templates:Object.fromEntries([...templates].map(([k,v])=>[k,{purpose:v.purpose,sha256:v.sha256}]))}
 const descriptorPath=path.join(directory,'bridge.json')
 try {
  await fs.mkdir(directory,{recursive:true,mode:0o700})
  for(let p=path.resolve(directory);;p=path.dirname(p)) {const st=await fs.lstat(p);if(st.isSymbolicLink())throw fail('DESCRIPTOR_LINK_FORBIDDEN');if(path.dirname(p)===p)break}
  try {const st=await fs.lstat(descriptorPath);if(st.isSymbolicLink())throw fail('DESCRIPTOR_LINK_FORBIDDEN')}catch(e){if(e.code!=='ENOENT')throw e}
  await fs.writeFile(path.join(directory,'.gitignore'),'*\n')
  const temp=descriptorPath+'.'+instance+'.tmp'
  await fs.writeFile(temp,JSON.stringify(descriptor),{mode:0o600,flag:'wx'});await fs.rename(temp,descriptorPath)
 } catch(e) {server.close();throw e}
 return {descriptor,async close(){disposed=true;for(const j of jobs.values())j.controller.abort();await new Promise(r=>server.close(r));try{const d=JSON.parse(await fs.readFile(descriptorPath,'utf8'));if(d.instance_id===instance)await fs.unlink(descriptorPath)}catch{}}}
}

export function registerAssistantJobs(ctx,{directory,enabled=true}={},log=()=>{}) {
 if(!enabled || typeof ctx?.inject!=='function')return false
 ctx.inject(['llm','agents','sessionProjections'],scope=>{
  let bridge,closed=false
  scope.effect?.(()=>()=>{closed=true;bridge?.close().catch(()=>{})})
  createAssistantJobBridge(scope,{directory,resolveSelection:sid=>readHostSelection(scope,sid)})
   .then(b=>{bridge=b;if(closed)b.close().catch(()=>{});else log('info','assistant job bridge ready (no model call until user enables suggestions)')})
   .catch(e=>log('warn','assistant job bridge unavailable ('+startupErrorCode(e)+')'))
 })
 return true
}
