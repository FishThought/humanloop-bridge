import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import readline from 'node:readline'
import {createAssistantJobBridge} from '../lib/assistant-job-bridge.js'
let calls=0
const mode=process.argv[3]||'good',directory=process.argv[2]
const releases=new Map()
if(mode==='manual')readline.createInterface({input:process.stdin}).on('line',line=>{try{releases.get(JSON.parse(line).release)?.()}catch{}})
const ctx={llm:{async prepareCall(config,signal,configure){const n=++calls;return{config:{...config,...configure({}, {})},stream(args){
 assert.deepEqual(args.tools,[]);const v=JSON.parse(args.messages[1].content[0].text).input
 return(async function*(){
  await fs.writeFile(path.join(directory,'study-received-'+n+'.json'),args.messages[1].content[0].text)
  if(mode==='manual')await new Promise(resolve=>{const done=()=>{releases.delete(n);signal.removeEventListener('abort',done);resolve()};releases.set(n,done);signal.addEventListener('abort',done,{once:true});if(signal.aborted)return done();fs.writeFile(path.join(directory,'study-waiting-'+n),'blocked')})
  const refs=Object.values(v.node_evidence).flat().slice(0,1)
  let out=v.purpose==='study_guide_generate'?{explanation:'对照记录中的线索，不把另一种预测判错',alternatives_note:'其他路线也可能有效，记录不证明唯一最优',pitfall_card:{lesson:'先核对证据再改变方向',boundary:'换路记录不证明旧路线一定不可行',evidence_refs:refs},evidence_refs:refs}:{socratic_question:'你会用哪条证据检验这个假设？',feedback:'把推测与记录中的证据分开',uncertainty:'没有执行替代路线，不能判断其必然结果',evidence_refs:refs}
  if(mode==='invalid')out.verified=true
  if(mode==='repair'&&n===1)out.evidence_refs=['E999999:1']
  yield{type:'text-delta',text:JSON.stringify(out)};yield{type:'usage',usage:{inputTokens:25,outputTokens:20,totalTokens:45}};yield{type:'finish',reason:{kind:'stop'}}
 })()
}}}}}
const bridge=await createAssistantJobBridge(ctx,{directory,resolveSelection:()=>({provider:'mock',model:'study-fixture'})})
console.log(JSON.stringify({ready:true,real_model_calls:0}));process.stdin.resume();process.on('SIGTERM',()=>bridge.close().finally(()=>process.exit(0)))
