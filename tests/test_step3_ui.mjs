import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { webcrypto } from 'node:crypto'
let checks=0
const ok=(value,message)=>{assert.ok(value,message);checks++}
const storage=new Map()
function context(extra={}){
 const c={crypto:webcrypto,TextEncoder,Uint8Array,console,URLSearchParams,Date,
  sessionStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},...extra}
 vm.createContext(c);vm.runInContext(fs.readFileSync('static/next/pending-writes.js','utf8'),c);return c
}
let c=context(),seen=[]
const initial={action:'guide',run_id:'r',epoch:1,binding_revision:3,text:'private-guidance',preview_hash:'p'}
try{await c.HLBPendingWrites.send(async(p,b)=>{seen.push({...b});throw Error('lost response')},'/control',initial)}catch{}
ok(c.HLBPendingWrites.pendingCount()===1,'unknown transport keeps pending')
ok([...storage.values()].every(x=>!x.includes('private-guidance')),'session cache stores no guidance')
c=context()
await c.HLBPendingWrites.send(async(p,b)=>{seen.push({...b});return {}},'/control',{...initial,binding_revision:8})
ok(seen[0].request_id===seen[1].request_id && seen[1].binding_revision===3,'reload retains exact ID and old fence')
ok(c.HLBPendingWrites.pendingCount()===0 && storage.size===0,'success clears pending')
try{await c.HLBPendingWrites.send(async()=>{throw Object.assign(Error('stale'),{status:400,data:{}})},'/control',initial)}catch{}
ok(c.HLBPendingWrites.pendingCount()===0,'explicit rejection permits fresh reviewed request')
let firstBuild
try{await c.HLBPendingWrites.send(async(p,b)=>{firstBuild=b.request_id;throw Object.assign(Error('interruption'),{status:409,data:{status:'failed'}})},'/build',{mode:'L1'})}catch{}
await c.HLBPendingWrites.send(async(p,b)=>{ok(b.request_id===firstBuild,'failed staged build reuses request ID');return {}},'/build',{mode:'L1'})
let decision
await c.HLBPendingWrites.send(async(p,b)=>{decision=b;return {}},'/workflow/decide',{action:'continue',checkpoint_id:'C1',expected_binding_revision:2})
ok(decision.request_id===decision.decision_id,'operator decision binds stable IDs')

class Element{
 constructor(tag='div'){this.tagName=tag;this.children=[];this._text='';this.value='';this.checked=false;this.hidden=false;this.disabled=false;this.className='';this.dataset={}}
 append(...xs){for(const x of xs){this.children.push(x);x.parentNode=this;if(this.tagName==='select'&&!this.value&&x.tagName==='option')this.value=x.value}}
 replaceChildren(...xs){this.children=[];this._text='';this.append(...xs)}
 set textContent(x){this._text=String(x);this.children=[]}
 get textContent(){return this._text+this.children.map(x=>x.textContent).join('')}
 get childElementCount(){return this.children.length}
}
const all=root=>[root,...root.children.flatMap(all)]
const main=new Element('main'),strip=new Element('section'),branch=new Element('details');main.append(strip,branch)
const document={getElementById:k=>k==='task-control-strip'?strip:k==='branch-workbench'?branch:null,createElement:tag=>new Element(tag),querySelector:()=>main}
const controlState={task_id:'t',run_id:'r',epoch:1,binding_revision:1,gate:'gate_blocked',inflight_count:0,unconfirmed_inflight:1,
 contract:{version:2,protected_paths:['C:/test/protected']},pause_contract_version:1,workspace_capture:{digest:'before'},delivery_receipt:{queued:true,replied:'unconfirmed',tree_updated:'unconfirmed'},latest_delivery:{delivery_id:'d',status:'uncertain',text:'guidance'}}
const requests=[]
const api=async(path,body)=>{
 if(path==='/api/branches/sources')return {sources:[{source_id:'source',anchors:[{anchor_id:'anchor',node_id:'A1',snapshot_seq:2,l2_candidate:false}]}]}
 if(path==='/api/branches/preview')return {brief:{preview:'<script>literal only</script>',brief_digest:'a'.repeat(64),binding_digest:'b'.repeat(64),budget:{start_allowed:true,status:'ready'}}}
 if(path==='/api/branches/from-anchor'){requests.push({path,body});return {task_id:'child',status:'waiting_host'}}
 if(!body)return structuredClone(controlState)
 requests.push({path,body:structuredClone(body)})
 if(body.action==='contract'){controlState.contract={version:3,protected_paths:body.contract.protected_paths};controlState.binding_revision++}
 if(body.action==='resolve_uncertain')controlState.latest_delivery.status='delivered'
 return {control:structuredClone(controlState),...(body.action==='workspace_review'?{workspace_review:{digest:'reviewed'}}:{})}
}
c=context({document,UIForms:{confirm:async()=>true},BridgeAPI:{request:api}})
vm.runInContext(fs.readFileSync('static/next/task-controls.js','utf8'),c)
const mounted=c.TaskControls.mount(api,()=>{},async()=>{},()=>{},()=>{})
mounted.render({task_id:'t',task:{objective:'goal',run_ids:['r']},workflow:{phase:'running'},control:{mode:'active',host:{active_task_id:'t',active_run_id:'r',namespace:'desktop',connected_at:Date.now()/1000}}})
const click=async(root,text)=>{const b=all(root).find(n=>n.tagName==='button'&&n.textContent===text);assert.ok(b,'missing '+text);await b.onclick()}
await click(strip,'刷新控制状态')
ok(strip.textContent.includes('未确认（宿主未提供关联事件）'),'UI never invents native reply')
await click(strip,'已核对 dsh 收到')
ok(requests.at(-1).body.resolution==='confirmed_delivered','uncertain requires explicit operation')
const pathBox=all(strip).find(n=>n.tagName==='textarea'&&n.placeholder?.includes('受保护'))
pathBox.value='C:/test/one\nC:/test/two';pathBox.oninput();await click(strip,'保存受保护路径合同')
ok(requests.at(-1).body.contract.protected_paths.length===2,'protected path editor wired')
await click(strip,'读取工作区漂移复核')
for(const label of all(strip).filter(n=>n.tagName==='label'))label.children[0].checked=true
await click(strip,'不改指导直接继续')
const sent=requests.at(-1).body
ok(sent.review_workspace_digest==='reviewed'&&sent.review_contract_version===3&&sent.accept_unconfirmed===true,'explicit reviews carried together')

const queued={task_id:'t',task:{objective:'goal',run_ids:[],delivery:{status:'queued'}},workflow:{phase:'awaiting_plan'},
 control:{mode:'pending',host:{pending_task_id:'t',connected_at:Date.now()/1000-100,binding_revision:1,applied_revision:0,busy:false}}}
mounted.render(queued);ok(strip.textContent.includes('目标宿主已离线'),'queued offline is not labeled busy')
queued.control.host.connected_at=Date.now()/1000;queued.control.host.busy=true
mounted.render(queued);ok(strip.textContent.includes('在线但正在执行'),'online busy identified')
queued.control.host.busy=false;mounted.render(queued)
ok(strip.textContent.includes('确认本次绑定与规则同步'),'online unacknowledged distinguished')
queued.control.host.applied_revision=1;mounted.render(queued)
ok(strip.textContent.includes('等待领取排队目标'),'synced queued does not claim delivered')

vm.runInContext(fs.readFileSync('static/next/branch-workbench.js','utf8'),c)
await click(branch,'读取受信来源与书签')
const mode=all(branch).filter(n=>n.tagName==='select')[1]
ok(mode.children[1].disabled,'L2 disabled without exact checkpoint candidate')
await click(branch,'预览当前模式六段简报（零写入）')
await click(branch,'确认创建 draft / unbound 分支')
const creation=requests.find(r=>r.path==='/api/branches/from-anchor')
ok(creation.body.expected_brief_digest==='a'.repeat(64)&&creation.body.expected_binding_digest==='b'.repeat(64),'creation pins both preview digests')
ok(branch.textContent.includes('尚未绑定或启动'),'creation does not start or bind')
ok(!requests.some(r=>r.path.endsWith('/bind-host')||r.path.endsWith('/actions')),'create action does not control a host')
for(const file of ['static/next/task-controls.js','static/next/branch-workbench.js'])ok(!fs.readFileSync(file,'utf8').includes('innerHTML'),'textContent-only new UI')
console.log(JSON.stringify({checks,source:'dom_fixture_not_browser',native_calls:0}))
