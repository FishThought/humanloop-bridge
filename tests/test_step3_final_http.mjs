// One final whole-chain run. Mock native agents, real temporary Python HTTP app.
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import { createHostRuntime } from '../lib/host-runtime.js'
const config=JSON.parse(process.argv[2]),base=`http://127.0.0.1:${config.port}`
let checks=0
const ok=(v,text)=>{assert.ok(v,text);checks++}
const hooks={},effects=[],messages=[]
let uncertainOnce=true
const makeAgent=(id,cwd)=>({status:'idle',session:{id,cwd},ctx:{systemPrompt:{section(){return()=>{}},context(){return()=>{}}}},
 async followup(message){messages.push({session:id,message});if(id==='freeze-chat'&&uncertainOnce){uncertainOnce=false;throw Error('fixture: native inbox accepted but transport reply lost')}}})
const parent=makeAgent('freeze-chat',config.workspace)
const runtime=createHostRuntime({on(k,f){hooks[k]=f},effect(f){effects.push(f)}},{host:'127.0.0.1',port:config.port,token:()=>null})
async function request(path,body){
 const response=await fetch(base+path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
 return {status:response.status,value:await response.json()}
}
async function post(path,body){const r=await request(path,body);assert.ok(r.status<300,JSON.stringify(r));return r.value}
const state=async()=> (await request(`/api/tasks/${config.task_id}/control`)).value
let serial=0
async function control(action,extra={}){const c=await state();return request(`/api/tasks/${config.task_id}/control`,{action,request_id:'chain-control-'+ ++serial,run_id:c.run_id,epoch:c.epoch,binding_revision:c.binding_revision,...extra})}
try{
 await hooks['agent/created']({agent:parent})
 parent.status='running';await hooks['agent/status']({agent:parent});await hooks['agent/pre-step']({agent:parent},async()=>{})
 const inflight={agent:parent,name:'read',arguments:{path:'main.txt'},callId:'chain-inflight'}
 ok((await runtime.pre(inflight)).allow,'fixture read admitted, no actual tool executed')
 ok((await control('pause')).status===200,'pause accepted')
 ok((await runtime.pre({agent:parent,name:'write',arguments:{path:'x'},callId:'chain-blocked'})).allow===false,'next admission blocked')
 parent.status='idle';await hooks['agent/status']({agent:parent})
 // agent/status intentionally schedules sync without returning its promise.
 // Wait for observed state, not a fixed timestamp or a fabricated native reply.
 for(let i=0;i<50&&(await state()).unconfirmed_inflight!==1;i++){
  await hooks['agent/pre-step']({agent:parent},async()=>{});await new Promise(r=>setTimeout(r,20))
 }
 ok((await state()).unconfirmed_inflight===1,'idle does not fake result, outstanding call unconfirmed')
 ok((await control('continue')).status===400,'unconfirmed requires explicit review')
 await fs.writeFile(config.workspace+'/main.txt','temporary integration drift')
 ok((await control('continue',{accept_unconfirmed:true})).value.error.includes('workspace_drift'),'workspace drift rejected')
 const contract=await control('contract',{contract:{protected_paths:[config.workspace+'/locked.txt']}})
 ok(contract.status===200,'protected path contract edited')
 const review=await control('workspace_review'),text='Read the handoff and replan. This test invokes no model.'
 const preview=await control('preflight',{text})
 const c=await state(),guideBody={action:'guide',request_id:'chain-guide',run_id:c.run_id,epoch:c.epoch,binding_revision:c.binding_revision,
  text,preview_hash:preview.value.preview_hash,accept_unconfirmed:true,review_workspace_digest:review.value.workspace_review.digest,review_contract_version:c.contract.version}
 const guide=await post(`/api/tasks/${config.task_id}/control`,guideBody)
 const replay=await post(`/api/tasks/${config.task_id}/control`,guideBody)
 ok(guide.delivery.delivery_id===replay.delivery.delivery_id,'guidance retry same delivery ID')
 await hooks['agent/pre-step']({agent:parent},async()=>{})
 ok((await state()).latest_delivery.status==='uncertain','native uncertain preserved')
 const count=messages.length
 await hooks['agent/pre-step']({agent:parent},async()=>{})
 ok(messages.length===count,'uncertain never auto-resends')
 ok((await control('resolve_uncertain',{delivery_id:guide.delivery.delivery_id,resolution:'confirmed_delivered'})).status===200,'operator confirms received')
 const delivered=await state()
 ok(delivered.latest_delivery.status==='delivered'&&delivered.delivery_receipt.replied==='unconfirmed'&&delivered.delivery_receipt.tree_updated==='unconfirmed','four receipts honest without native association')

 async function brief(mode,guidance){return (await post('/api/branches/preview',{source_id:'chain',anchor_id:config.anchor_id,mode,guidance})).brief}
 function buildBody(p,request_id,mode,guidance){return {request_id,source_id:'chain',anchor_id:config.anchor_id,mode,guidance,expected_brief_digest:p.brief_digest,expected_binding_digest:p.binding_digest}}
 const leftPreview=await brief('L1_context_only','Try route A'),leftBody=buildBody(leftPreview,'chain-build-left','L1_context_only','Try route A')
 ok((await request('/api/branches/from-anchor',{...leftBody,request_id:'chain-bad-digest',expected_binding_digest:'0'.repeat(64)})).status===409,'bad binding digest rejected')
 const failed=await request('/api/branches/from-anchor',leftBody)
 ok(failed.status===409&&failed.value.failed_stage==='published','HTTP build interrupted after single publication')
 const checkpoint=(await request('/api/branches/builds/chain-build-left')).value
 ok(checkpoint.status==='failed','persisted failed build visible')
 const left=await post('/api/branches/from-anchor',leftBody)
 ok(left.task_id===failed.value.task_id&&left.status==='waiting_host','same build resumes and registers once')
 const again=await post('/api/branches/from-anchor',leftBody)
 ok(again.task_id===left.task_id,'completed retry has no duplicate task')
 ok((await fs.readdir(left.workspace_dir)).length===0,'L1 did not copy historical files')
 const manifest=JSON.parse(await fs.readFile(left.manifest_path,'utf8'))
 ok(manifest.overflow_manifest.length>0&&manifest.frozen_contract.protected_paths.length===0,'overflow included; frozen anchor contract not latest parent contract')
 const rightPreview=await brief('L1_context_only','Try route B'),right=await post('/api/branches/from-anchor',buildBody(rightPreview,'chain-build-right','L1_context_only','Try route B'))
 const l2Preview=await brief('L2_workspace_restorable','Restore exact checkpoint'),l2=await post('/api/branches/from-anchor',buildBody(l2Preview,'chain-build-l2','L2_workspace_restorable','Restore exact checkpoint'))
 ok(l2.restore_verified&&await fs.readFile(l2.workspace_dir+'/main.txt','utf8')==='before','exact L2 blob, not changed parent disk, restored')
 const task=(await request('/api/tasks/'+left.task_id)).value.task.task
 const unbound=(await request(`/api/hosts/${task.host_key}/binding`)).value.host
 ok((await request(`/api/tasks/${left.task_id}/actions`,{action:'start',request_id:'chain-unbound-start',expected_epoch:unbound.activation_epoch,expected_run_id:null,expected_binding_revision:unbound.binding_revision})).status===400,'unbound branch cannot start')
 const child=makeAgent('chain-child',left.workspace_dir)
 await hooks['agent/created']({agent:child})
 const hosts=(await request('/api/hosts')).value.hosts,h=hosts.find(x=>x.external_session_id==='chain-child')
 await post(`/api/tasks/${left.task_id}/bind-host`,{host_key:h.host_key,request_id:'chain-bind',expected_binding_revision:h.binding_revision})
 ok((await request('/api/tasks/'+left.task_id)).value.task.task.run_ids.length===0,'binding alone starts no run')
 const startBody={action:'start',request_id:'chain-explicit-start',expected_epoch:h.activation_epoch,expected_run_id:null,expected_binding_revision:h.binding_revision}
 await post(`/api/tasks/${left.task_id}/actions`,startBody)
 await hooks['agent/pre-step']({agent:child},async()=>{})
 await post(`/api/tasks/${left.task_id}/actions`,startBody)
 await hooks['agent/pre-step']({agent:child},async()=>{})
 ok(messages.filter(x=>x.session==='chain-child').length===1,'explicit start stable across changed epoch, one native followup')
 ok((await runtime.pre({agent:child,name:'write',arguments:{path:'a.py'},callId:'before-approval'})).allow===false,'parent approval never inherited')
 let cb=(await request(`/api/hosts/${h.host_key}/binding`)).value.host
 const plan=await post(`/api/sessions/${left.task_id}/workflow/plan`,{run_id:cb.active_run_id,epoch:cb.activation_epoch,base_revision:0,steps:[{step_id:'S1',title:'Read and report',done_when:'test observation'}]})
 cb=(await request(`/api/hosts/${h.host_key}/binding`)).value.host
 await post(`/api/sessions/${left.task_id}/workflow/decide`,{run_id:cb.active_run_id,epoch:cb.activation_epoch,expected_binding_revision:cb.binding_revision,request_id:'chain-approve',decision_id:'chain-approve',checkpoint_id:plan.checkpoint_id,plan_revision:1,action:'continue'})
 await hooks['agent/pre-step']({agent:child},async()=>{})
 const call={agent:child,name:'write',arguments:{path:'a.py'},callId:'after-approval'}
 ok((await runtime.pre(call)).allow,'new branch approved separately')
 await runtime.post(call,{is_error:false,content:[{type:'text',text:'fixture observation; no tool actually executed'}]})
 const compared=(await request('/api/branches/compare?'+new URLSearchParams({left:left.task_id,right:right.task_id}))).value
 ok(compared.premise.comparable&&!compared.automatic_ranking,'same premise comparison without ranking')
 ok(compared.changes.files.some(x=>x.path==='a.py'&&x.left.state==='observed_only'),'file observation not fake verification')
 ok(compared.costs.left.assistant.tokens.input_tokens===null&&compared.dead_ends_and_errors.ruled_out.left_only===null,'unknown usage and dead ends remain null')
 const unequal=(await request('/api/branches/compare?'+new URLSearchParams({left:left.task_id,right:l2.task_id}))).value
 ok(!unequal.premise.comparable&&unequal.premise.differences.includes('restore_level'),'different restore assumptions visibly incomparable')
 console.log(JSON.stringify({checks,host:'mock',server:'real_local_temporary',model_calls:0,actual_native_tools_executed:0,created_test_branches:3,
  published_interruption_recovered:true,native_acceptance:'not_performed',browser_acceptance:'not_performed'}))
}finally{for(const f of effects){const dispose=f();if(typeof dispose==='function')dispose()}await new Promise(r=>setTimeout(r,60))}
