import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import readline from 'node:readline'
import { createAssistantJobBridge } from '../lib/assistant-job-bridge.js'
const dir=process.argv[2],mode=process.argv[3]||'good';let calls=0
const releases=new Map()
if(mode==='manual')readline.createInterface({input:process.stdin}).on('line',line=>{try{releases.get(JSON.parse(line).release)?.()}catch{}})
const ctx={llm:{async prepareCall(config,signal,configure){
 const attempt=++calls
 return {config:{...config,...configure({maxTokens:config.maxTokens},{})},stream(args){
  assert.deepEqual(args.tools,[])
  const input=JSON.parse(args.messages[1].content[0].text).input
  return(async function*(){
   await fs.writeFile(path.join(dir,'received-'+attempt+'.json'),args.messages[1].content[0].text)
   if(mode==='manual')await new Promise(resolve=>{
    const done=()=>{releases.delete(attempt);signal.removeEventListener('abort',done);resolve()}
    releases.set(attempt,done);signal.addEventListener('abort',done,{once:true});if(signal.aborted)return done()
    fs.writeFile(path.join(dir,'waiting-'+attempt),'blocked')
   })
   if(mode==='tool'){yield{type:'tool-call',name:'write'};return}
   const node=input.allowed_node_ids[0],refs=input.node_evidence[node].slice(0,1)
   const beat={node_id:node,evidence_refs:refs,observed_facts:'记录了观察，未证明整体验收',model_claims:'',plain_interpretation:'先核对线索，再判断下一步',missing_evidence:'没有挂载完整原始录像'}
   const out=input.purpose==='storyline_explain'?{plain_summary:'仍需结合证据核对这条路线',beats:[beat],analogy:null}:{...beat,plain_summary:'这是所选节点的保存摘要',analogy:null}
   if(mode==='unknown_node')beat.node_id='invented'
   if(mode==='future_ref')beat.evidence_refs=['E9999:1']
   if(mode==='green')out.verified=true
   if(mode==='text_green')out.plain_summary='任务已经通过验收'
   if(mode==='bad_analogy')out.analogy={relation_mapping:'路线像找路',valid_scope:'只说明关系',evidence_refs:refs}
   if(mode==='analogy')out.analogy={relation_mapping:'核对线索与寻找路标对应',valid_scope:'只解释信息不足时先核对',mismatch_boundary:'网络和道路不是同一套因果机制',evidence_refs:refs}
   if(input.purpose==='evidence_explain'&&mode==='unknown_node')out.node_id='invented'
   if(input.purpose==='evidence_explain'&&mode==='future_ref')out.evidence_refs=['E9999:1']
   yield{type:'text-delta',text:mode==='repair'&&attempt===1?'not json':JSON.stringify(out)}
   yield{type:'usage',usage:{inputTokens:30,outputTokens:20,totalTokens:50}}
   yield{type:'finish',reason:{kind:'stop'}}
  })()
 }}
}}}
const bridge=await createAssistantJobBridge(ctx,{directory:dir,resolveSelection:async sid=>{
 if(sid==='unavailable-original')return null
 let model='fixture-v1';try{model=(await fs.readFile(path.join(dir,'model-route.txt'),'utf8')).trim()}catch{}
 return{provider:'mock',model,reasoningEffort:'low'}
}})
console.log(JSON.stringify({ready:true,host:'mock',real_model_calls:0}));process.stdin.resume()
process.on('SIGTERM',()=>bridge.close().finally(()=>process.exit(0)))
