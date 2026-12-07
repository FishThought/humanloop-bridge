import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
let checks=0
const ok=v=>{assert.ok(v);checks++}
class E {
 constructor(tag){this.tagName=tag;this.children=[];this.value='';this.dataset={};this._text=''}
 append(...x){this.children.push(...x)}
 replaceChildren(...x){this.children=[];this._text='';this.append(...x)}
 set textContent(v){this._text=String(v);this.children=[]}
 get textContent(){return this._text+this.children.map(x=>x.textContent||'').join('')}
}
const all=n=>[n,...n.children.flatMap(all)]
const calls=[]
const current={version:0,gate_revision:0,status:'unconfirmed',objective:'目标',items:[]}
const api=async(path,body)=>{
 if(body)calls.push({path,body})
 if(path.endsWith('/control'))return {run_id:'r',epoch:1,binding_revision:1}
 if(path.endsWith('/contracts'))return {current,versions:[],drafts:[]}
 if(path.endsWith('/assistant'))return {context:{context_id:'ctx'},settings:{enabled:false,rounds:0},jobs:[],questions:[]}
 if(path.endsWith('/contracts/drafts'))return {draft:{draft_id:'draft',base_version:0,diff_hash:'bound',...body}}
 if(path.endsWith('/contracts/confirm'))return {requires_plan_review:false}
 if(path.endsWith('/delivery-matrix'))return {claims:[],criteria:[{text:'<script>literal</script>',status:'not_assessed'}],report_identity:{}}
 return {}
}
const c={document:{createElement:tag=>new E(tag)},UIForms:{confirm:async()=>true},HLBPendingWrites:{send:async(api,p,b)=>api(p,{...b,request_id:'stable'})}}
vm.createContext(c);vm.runInContext(fs.readFileSync('static/next/contract-workbench.js','utf8'),c)
const root=c.ContractWorkbench.mount(api,'t')
const click=async label=>{const b=all(root).find(x=>x.tagName==='button'&&x.textContent===label);assert.ok(b,label);await b.onclick()}
ok(calls.length===0)
await click('从当前合同载入编辑器');ok(all(root).some(x=>x.tagName==='textarea'&&x.value==='目标'))
await click('添加草稿条款');const field=all(root).find(x=>x.tagName==='fieldset');field.children.find(x=>x.placeholder==='要求是什么').value='兼容性'
await click('生成待确认草稿');ok(calls.at(-1).body.items[0].text==='兼容性')
ok(!calls.some(x=>x.path.endsWith('/contracts/confirm')))
await click('明确确认本份草稿');ok(calls.some(x=>x.body.expected_diff_hash==='bound'))
await click('读取确定性双轨收货单');ok(root.textContent.includes('<script>literal</script>'))
ok(all(root).some(x=>x.dataset.verification==='not_assessed'))
await click('启用智能合同建议（会调用模型）');ok(calls.at(-1).body.consent_model_calls===true)
ok(calls.every(x=>x.body.run_id==='r'&&x.body.epoch===1&&x.body.binding_revision===1))
ok(!fs.readFileSync('static/next/contract-workbench.js','utf8').includes('innerHTML'))
current.items=[{criterion_id:'c1',text:'first',enforcement_support:'requires_manual_verification',scope:[]},{criterion_id:'c2',text:'second',enforcement_support:'receipt_required',scope:['a.py']}]
await click('读取合同与建议');const picker=all(root).find(x=>x.dataset.role==='criterion-picker');picker.value='c2'
await click('准备选中配方（不执行测试）');ok(calls.at(-1).body.criterion_id==='c2')
ok(calls.at(-1).body.recipe_id==='unittest_summary_v1')
console.log(JSON.stringify({checks,dom:'fixture_not_browser',real_model_calls:0}))
