import assert from 'node:assert/strict'
import { createAssistantJobBridge } from '../lib/assistant-job-bridge.js'
import fs from 'node:fs/promises'
import path from 'node:path'
import readline from 'node:readline'
let calls=0
const mode=process.argv[3]||'good'
const releases=new Map()
if(mode==='manual')readline.createInterface({input:process.stdin}).on('line',line=>{try{releases.get(JSON.parse(line).release)?.()}catch{}})
const ctx={llm:{async prepareCall(config,signal,configure){calls++;const attempt=calls
 return{config:{...config,...configure({maxTokens:config.maxTokens},{reasoning:{efforts:[{id:'none'}]}})},stream(args){
  assert.deepEqual(args.tools,[]);const c=JSON.parse(args.messages[1].content[0].text).input
  return(async function*(){
   if(mode==='slow')await new Promise(r=>setTimeout(r,1000))
   if(mode==='manual')await new Promise((resolve,reject)=>{
    const finish=()=>{releases.delete(attempt);signal.removeEventListener('abort',finish);resolve()}
    releases.set(attempt,finish);signal.addEventListener('abort',finish,{once:true})
    if(signal.aborted)return finish()
    fs.writeFile(path.join(process.argv[2],'waiting-'+attempt),'blocked').catch(reject)
   })
   if(mode==='tool'){yield{type:'tool-call',name:'write'};return}
   const out={context_id:c.context_id,review_kind:'advisory_review',summary:'仅供人工审阅，未执行测试',findings:[],limitations:['所选文件与hunk有限，不证明整体安全']}
   if(c.purpose==='diff_review'){
    const h=c.diff.hunks[0],line=h?.lines.find(l=>l.op==='+')||h?.lines.find(l=>l.op==='-')
    out.navigation=h?[{hunk_id:h.hunk_id,priority:'must_review',reason:'核对状态变化'}]:[];out.reviewed_hunk_ids=h?[h.hunk_id]:[]
    if(line)out.findings=[{hunk_id:h.hunk_id,side:line.new==null?'old':'new',line:line.new??line.old,kind:'other',observation:'此处有版本化改动',hypothesis:'可能影响调用方',recommendation:'人工核对相应接口与测试',evidence_refs:[h.hunk_id]}]
   }else if(c.criteria_ids.length)out.findings=[{subject_kind:'criterion',subject_id:c.criteria_ids[0],assessment:'needs_evidence',explanation:'需按已确认标准补核验，不自行变绿',evidence_refs:[]}]
   if(mode==='invalid_grade')out.verified=true
   yield{type:'text-delta',text:mode==='repair'&&attempt===1?'bad-json':JSON.stringify(out)}
   yield{type:'usage',usage:{inputTokens:30,outputTokens:20,totalTokens:50}};yield{type:'finish',reason:{kind:'stop'}}
  })()
 }}
}}}
const bridge=await createAssistantJobBridge(ctx,{directory:process.argv[2],resolveSelection:()=>({provider:'mock',model:'fixture'})})
console.log(JSON.stringify({ready:true,host:'mock',real_model_calls:0}));process.stdin.resume()
process.on('SIGTERM',()=>bridge.close().finally(()=>process.exit(0)))
