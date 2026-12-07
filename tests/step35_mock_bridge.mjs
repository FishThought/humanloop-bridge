import assert from 'node:assert/strict'
import { createAssistantJobBridge } from '../lib/assistant-job-bridge.js'
const ctx={llm:{async prepareCall(config,signal,configure){
 const resolved={...config,...configure({maxTokens:config.maxTokens},{reasoning:{efforts:[{id:'none'}]}})}
 return {config:resolved,stream(args){
  assert.deepEqual(args.tools,[])
  const c=JSON.parse(args.messages[1].content[0].text).input
  const out={context_id:c.context_id,suggestions:[{kind:'advisory',text:'保持接口兼容',scope:[],check:{},reason:'避免调用方受影响',example:'随意改名会使旧调用失败',evidence_refs:[],uncertainty:'调用方尚未核对'}],
   clarification:{question:'更关注哪项？',options:[{id:'a',label:'保持兼容'},{id:'b',label:'调整接口'}]}}
  return(async function*(){yield {type:'text-delta',text:JSON.stringify(out)};yield {type:'usage',usage:{inputTokens:30,outputTokens:20,totalTokens:50}};yield{type:'finish',reason:{kind:'stop'}}})()
 }}
}}}
const bridge=await createAssistantJobBridge(ctx,{directory:process.argv[2],resolveSelection:()=>({provider:'mock',model:'fixture'})})
console.log(JSON.stringify({ready:true,host:'mock',real_model_calls:0}))
process.stdin.resume()
process.on('SIGTERM',()=>bridge.close().finally(()=>process.exit(0)))
