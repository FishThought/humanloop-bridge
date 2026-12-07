import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
let checks=0
const ok=v=>{assert.ok(v);checks++}
class E{constructor(tag){this.tagName=tag;this.children=[];this.dataset={};this._text='';this.value=''}append(...v){this.children.push(...v)}replaceChildren(...v){this._text='';this.children=[];this.append(...v)}set textContent(v){this._text=String(v);this.children=[]}get textContent(){return this._text+this.children.map(x=>x.textContent||'').join('')}}
const all=n=>[n,...n.children.flatMap(all)],calls=[]
let architecture={current:null,plan_revision:1}
const h={hunk_id:'H1',path:'a.py',priority:'must_review',old_start:1,new_start:1,old_sha256:'old',new_sha256:'new',intent_evidence_refs:[],lines:[{op:'+',old:null,new:1,text:'<script>literal source</script>'}]}
const context={context_id:'ctx',purpose:'diff_review',paths:['a.py'],report:{hunks:[h],local_findings:[],files:[]},model_input:{diff:{hunks:[h]},matrix:{criteria:[{status:'not_assessed'}]},limitations:['bounded']}}
const job={job_id:'j',purpose:'diff_review',context_id:'ctx',state:'succeeded',stale:false,validity:{current:true},usage_attempts:[],
 result:{summary:'仅供审阅',findings:[{hunk_id:'H1',path:'a.py',line:1,side:'new',observation:'<script>literal finding</script>',hypothesis:'待核对',recommendation:'补测试',evidence_refs:['H1']}],navigation:[],unreviewed_hunk_ids:[],limitations:['未验证']}}
const api=async(p,b)=>{
 if(b)calls.push({path:p,body:b})
 if(p.endsWith('/control'))return{run_id:'r',epoch:1,binding_revision:2}
 if(p.endsWith('/architecture-cards')){if(b)architecture={current:{attachment_revision:1,lines:b.lines},plan_revision:1};return architecture}
 if(p.endsWith('/code-review/catalog'))return{paths:['a.py'],baseline_available:true,omitted_paths:0}
 if(p.endsWith('/review-contexts'))return{context}
 if(p.endsWith('/assistant/jobs'))return{job}
 if(p.endsWith('/assistant/jobs/j'))return structuredClone(job)
 if(p.endsWith('/cancel'))return{job}
 throw Error(p)
}
const c={document:{createElement:t=>new E(t)},UIForms:{confirm:async()=>true},HLBPendingWrites:{send:async(api,p,b)=>api(p,{...b,request_id:'stable'})}}
vm.createContext(c);vm.runInContext(fs.readFileSync('static/next/code-review-workbench.js','utf8'),c)
const root=c.CodeReviewWorkbench.mount(api,'task'),click=async label=>{const b=all(root).find(x=>x.tagName==='button'&&x.textContent===label);assert.ok(b,label);await b.onclick()}
ok(calls.length===0);await click('读取当前计划附件与文件目录');ok(calls.length===0)
for(const t of all(root).filter(x=>x.tagName==='textarea'))t.value='无此需求，已经核对原因'
await click('保存可选三行架构附件');ok(Object.keys(calls.at(-1).body.lines).length===3);ok(calls.at(-1).body.plan_revision===1)
await click('准备版本化Diff与收货矩阵（0模型调用）');ok(calls.at(-1).path.endsWith('/review-contexts'))
ok(root.textContent.includes('<script>literal source</script>'));ok(root.textContent.includes('阅读优先级不是验收等级'))
const boxes=all(root).filter(x=>x.tagName==='input'&&x.checked);boxes[0].checked=false;boxes[0].onchange();let count=calls.length
await click('请求高信号审阅（可能新增计费）');ok(calls.length===count);ok(root.textContent.includes('hunk选择已改变，先重建模型材料'))
await click('按勾选hunk重建模型材料（0模型调用）');ok(calls.at(-1).body.hunk_ids.length===0)
await click('请求高信号审阅（可能新增计费）');ok(calls.at(-1).body.confirm_additional_cost===true)
ok(root.textContent.includes('<script>literal finding</script>'));ok(root.textContent.includes('假设，不是验证结果'))
ok(!calls.some(x=>x.path.includes('/workflow/decide')||x.body.action==='guide'))
job.stale=true;job.validity.current=false;await click('刷新审阅与独立账单');ok(root.textContent.includes('旧材料/未核对当前版本'))
await click('取消本页审阅');ok(calls.at(-1).path.endsWith('/cancel'))
ok(!fs.readFileSync('static/next/code-review-workbench.js','utf8').includes('innerHTML'))
console.log(JSON.stringify({checks,dom:'fixture_not_browser',real_model_calls:0,worker_messages:0}))
