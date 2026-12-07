import assert from 'node:assert/strict'
import { createAssistantJobBridge } from '../lib/assistant-job-bridge.js'
let calls=0
const mode=process.argv[3]||'good'
const ctx={llm:{async prepareCall(config,signal,configure){calls++;const attempt=calls
 return {config:{...config,...configure({maxTokens:config.maxTokens},{reasoning:{efforts:[{id:'none'}]}})},stream(args){
  assert.deepEqual(args.tools,[])
  const c=JSON.parse(args.messages[1].content[0].text).input
  return(async function*(){
   if(mode==='slow')await new Promise(r=>setTimeout(r,1000))
   if(mode==='tool'){yield{type:'tool-call',name:'write'};return}
   const out={context_id:c.context_id,simulation_kind:'advisory_preview',
    predictions:Array.from({length:3},(_,i)=>({step:i+1,action:['可能先核对当前文件','可能修改缓存模块','可能运行针对性验证'][i],paths:[],contract_effect:'unknown',evidence_refs:[],uncertainty:'实际步骤由工作Agent另行决定'})),
    assumptions:[{text:'工作Agent可能默认保留接口兼容',evidence_refs:[],uncertainty:'指导没有明确此点'}],
    uncovered:[{text:'未真正执行工具或检查外部副作用',evidence_refs:[],uncertainty:'这不是试跑'}]}
   yield {type:'text-delta',text:mode==='repair'&&attempt===1?'invalid-json':JSON.stringify(out)}
   yield {type:'usage',usage:{inputTokens:30,outputTokens:20,totalTokens:50}}
   yield {type:'finish',reason:{kind:'stop'}}
  })()
 }}
}}}
const bridge=await createAssistantJobBridge(ctx,{directory:process.argv[2],resolveSelection:()=>({provider:'mock',model:'fixture'})})
console.log(JSON.stringify({ready:true,host:'mock',real_model_calls:0}))
process.stdin.resume()
process.on('SIGTERM',()=>bridge.close().finally(()=>process.exit(0)))
