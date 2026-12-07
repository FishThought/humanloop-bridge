import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
let checks=0,guidance='先核对再修改'
const ok=v=>{assert.ok(v);checks++}
class E{constructor(tag){this.tagName=tag;this.children=[];this._text='';this.value='';this.dataset={}}append(...x){this.children.push(...x)}replaceChildren(...x){this.children=[];this._text='';this.append(...x)}set textContent(v){this._text=String(v);this.children=[]}get textContent(){return this._text+this.children.map(x=>x.textContent||'').join('')}}
const all=n=>[n,...n.children.flatMap(all)],calls=[],branch=new E('details')
const context={context_id:'ctx',model_input:{guidance:'frozen'},expires_at:999}
const job={job_id:'job',purpose:'guidance_preview',context_id:'ctx',state:'succeeded',validity:{current:true},stale:false,attempts:1,usage_attempts:[],
 result:{predictions:[{action:'<script>literal prediction</script>',paths:['new.py'],contract_effect:'unknown',evidence_refs:[],uncertainty:'未执行'}],assumptions:[],uncovered:[]}}
const api=async(p,b)=>{
 if(b)calls.push({path:p,body:b})
 if(p.endsWith('/control'))return{run_id:'run',epoch:1,binding_revision:2}
 if(p.endsWith('/decision-sources'))return{sources:[]}
 if(p.endsWith('/decision-contexts'))return{context}
 if(p.endsWith('/assistant/jobs'))return{job}
 if(p.endsWith('/cancel'))return{job:{...job,state:'cancelled_unknown_upstream'}}
 if(p.endsWith('/assistant/jobs/job'))return structuredClone(job)
 throw Error(p)
}
const c={document:{createElement:t=>new E(t),getElementById:id=>id==='branch-workbench'?branch:null},UIForms:{confirm:async()=>true},HLBPendingWrites:{send:async(api,p,b)=>api(p,{...b,request_id:'stable'})},console}
vm.createContext(c);vm.runInContext(fs.readFileSync('static/next/guidance-preview.js','utf8'),c)
const view=c.GuidancePreview.mount(api,'task',()=>guidance),root=view.root
const click=async text=>{const b=all(root).find(x=>x.tagName==='button'&&x.textContent===text);assert.ok(b,text);await b.onclick()}
ok(calls.length===0)
await click('准备只读预演上下文（0模型调用）');ok(calls.length===1&&calls[0].path.endsWith('/decision-contexts'))
ok(calls[0].body.guidance===guidance)
await click('请求只读推演（可能新增计费）');ok(calls.at(-1).body.purpose==='guidance_preview')
ok(calls.at(-1).body.confirm_additional_cost===true)
ok(root.textContent.includes('<script>literal prediction</script>'))
ok(root.textContent.includes('隐含假设')&&root.textContent.includes('未覆盖与不确定性'))
ok(!calls.some(x=>x.path.endsWith('/control')||x.path.includes('/branches/from-anchor')))
guidance='新指导';view.invalidate();const count=calls.length;await click('请求只读推演（可能新增计费）');ok(calls.length===count)
ok(root.textContent.includes('先准备当前指导与锚点的上下文'))
await click('打开既有隔离分支入口（另行确认）');ok(branch.open===true);ok(calls.length===count)
guidance='先核对再修改';await click('准备只读预演上下文（0模型调用）');job.stale=true;job.validity.current=false
await click('请求只读推演（可能新增计费）');ok(root.textContent.includes('旧预演／未核对当前输入'))
await click('取消本页预演（不保证上游立即停止计费）');ok(calls.at(-1).path.endsWith('/cancel'))
ok(!fs.readFileSync('static/next/guidance-preview.js','utf8').includes('innerHTML'))
console.log(JSON.stringify({checks,dom:'fixture_not_browser',real_model_calls:0,worker_messages:0}))
