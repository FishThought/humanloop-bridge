import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
let checks=0
const ok=(v,message)=>{assert.ok(v,message);checks++}
class E{
 constructor(tag='div'){this.tagName=tag;this.children=[];this._text='';this.dataset={};this.value='';this.hidden=false;this.open=false;this.attributes={}}
 append(...xs){for(const x of xs){this.children.push(x);x.parentNode=this}}
 replaceChildren(...xs){this.children=[];this._text='';this.append(...xs)}
 setAttribute(k,v){this.attributes[k]=v}
 set textContent(v){this._text=String(v);this.children=[]}
 get textContent(){return this._text+this.children.map(x=>x.textContent||'').join('')}
}
const all=x=>[x,...x.children.flatMap(all)],nodes=new Map(),storage=new Map(),requests=[],actions=[]
const $=id=>{if(!nodes.has(id))nodes.set(id,new E());return nodes.get(id)}
const tabs=['storyline','tree','artifacts','pivots'].map(v=>{const e=new E('button');e.dataset.readerView=v;return e})
const document={body:new E('body'),getElementById:$,createElement:t=>new E(t),querySelectorAll:q=>q==='[data-reader-view]'?tabs:[]}
const c={document,localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v)},location:{hash:''},URLSearchParams,console}
vm.createContext(c);vm.runInContext(fs.readFileSync('translator/reader_step4.js','utf8'),c)
const meta={snapshot_id:'s12',identity:{semantic_seq:12}},state={displayed:meta,locked:true,focus:'A2',selected:'C1',risks:['live-risk'],viewport:{x:12,y:32,scale:1.2}}
const data=(id='s12',seq=12)=>({display_snapshot_id:id,through_seq:seq,
 verification_view:{real_user_confirmed:false,summary:{required_verified:0,required_total:1}},study_eligibility:{learning_mode:'process_browse_only',badge_label:'过程浏览态',reason_codes:['offline_no_receipts']},
 views:{storyline:{goal:'HTTP 403'},artifacts:{items:[{path:'<img src=x onerror=alert(1)>',source_refs:['E4:0'],node_ids:['C1']}],criteria:[],unresolved_issues:[]},
 pivots:{notice:'当时观察，不是唯一正确答案',candidates:[{from_id:'A1',node_id:'A2',reason:'换路',before_cut:3,after_cut:4,reason_basis:'model_self_report',evidence_refs:['E4:0']}],ruled_out_attempts:[]}},
 glossary:{glossary_revision:'fixture-v1',entries:[{term:'403',aliases:[],plain_role:'服务端拒绝本次访问',not_proven_note:'具体原因未证明'}]}})
const api=async p=>{requests.push(p);return data()}
const view=c.HumanloopStep4.mount({api,getState:()=>state,focusNode:id=>actions.push(['focus',id]),locateNode:r=>actions.push(['locate',r.node_id]),evidence:r=>actions.push(['ref',r])})
ok(requests.length===0,'mount does not dispatch')
await view.load(meta);ok(requests.length===1&&requests[0].startsWith('/api/reader/step4/view?'),'only read model called')
const before=JSON.stringify(state)
for(const tab of tabs){tab.onclick();ok(JSON.stringify(state)===before,'view does not mutate lock, snapshot, focus, selected, risks or viewport')}
ok(requests.length===1,'four views reuse the same payload')
view.setView('artifacts');ok($('step4-content').textContent.includes('<img src=x onerror=alert(1)>'),'untrusted path is literal')
ok(all($('step4-content')).find(e=>e.tagName==='strong').children.length===0,'path is never HTML')
let b=all($('step4-content')).find(e=>e.tagName==='button'&&e.textContent==='定位关联节点 C1');b.onclick();ok(actions.at(-1)[1]==='C1','artifact selects global node ID')
view.setView('pivots');ok($('step4-content').textContent.includes('不是唯一正确答案'),'does not teach original route as unique answer')
b=all($('step4-content')).find(e=>e.tagName==='button'&&e.textContent==='E4:0');b.onclick();ok(actions.at(-1)[0]==='ref','pivot can drill into its evidence')
for(const level of ['expert','intermediate','novice']){$('step4-familiarity').onchange({target:{value:level}});ok(view.getPreferences().familiarity===level,'profile reversible');ok(JSON.stringify(state)===before,'profile does not reset shared state')}
$('step4-goal').onchange({target:{value:'debug'}});ok(view.getPreferences().goal_mode==='debug','second dimension independent')
$('step4-familiarity').onchange({target:{value:'expert'}});$('step4-term-query').value='403';$('step4-term-query').oninput()
const term=$('step4-terms').children[0];term.open=true;ok(term.textContent.includes('具体原因未证明')&&term.open,'expert can expand a neutral term')
ok(requests.length===1,'preference and term gestures never invoke jobs')
$('step4-how').open=true;$('step4-how').ontoggle();ok(document.body.dataset.showHow==='true','How explicitly unfolds without changing facts')
$('step4-how').open=false;$('step4-how').ontoggle();ok(document.body.dataset.showHow==='false'&&JSON.stringify(state)===before,'How folds without resetting view state')
ok(!storage.get('humanloop.reader.preferences.v1').includes('E4:'),'preference storage contains no evidence')
ok($('step4-eligibility').dataset.mode==='process_browse_only','unverified sample stays gray')
view.setView('tree');ok($('storyline').hidden&&$('step4-content').hidden,'tree reuses existing canvas instead of another tree')
const stale=[]
const asyncView=c.HumanloopStep4.mount({api:p=>new Promise(resolve=>stale.push(resolve)),getState:()=>state,focusNode(){},locateNode(){},evidence(){}})
const old=asyncView.load(meta);state.displayed={snapshot_id:'s14',identity:{semantic_seq:14}};const latest=asyncView.load(state.displayed)
stale[1](data('s14',14));await latest;stale[0](data());await old
ok(asyncView.getPayload().display_snapshot_id==='s14','late old response cannot overwrite newer snapshot')
ok($('step4-content').dataset.snapshotId==='s14','rendered projection stays version-consistent')
vm.runInContext(fs.readFileSync('static/next/reader-links.js','utf8'),c)
const links=c.ReaderLinks.mount(async()=>({links:[{source_id:'registered',available:true,study_eligibility:{learning_mode:'process_browse_only'}},{source_id:'../unsafe',available:true}]}),'task1')
await new Promise(resolve=>setImmediate(resolve));ok(links.children.length===1,'unverified source has browse only; unsafe ID excluded')
ok(links.children[0].href==='/reader?source=registered','navigation carries ID only')
const eligible=c.ReaderLinks.mount(async()=>({links:[{source_id:'formal',available:true,study_eligibility:{learning_mode:'eligible_verified'}}]}),'task2')
await new Promise(resolve=>setImmediate(resolve));ok(eligible.children.length===2,'learning link appears only after eligibility')
ok(eligible.children[1].href.endsWith('#view=pivots&goal=review_study'),'learning link selects view, not an auth token')
const none=c.ReaderLinks.mount(async()=>({links:[]}),'task3');await new Promise(resolve=>setImmediate(resolve));ok(none.textContent.includes('不自动创建'),'missing source never triggers registration')
for(const f of ['translator/reader_step4.js','static/next/reader-links.js']){const s=fs.readFileSync(f,'utf8');ok(!s.includes('innerHTML'),'no HTML injection');ok(!s.includes('assistant/jobs'),'no model dispatch')}
ok(fs.readFileSync('translator/reader_app.js','utf8').includes('step4?.load(state.displayed)'),'real reader mounts same-snapshot module')
const focusBody=fs.readFileSync('translator/reader_app.js','utf8').match(/function focusNode\(id\) \{([\s\S]*?)\n  \}/)[1]
const navigation=[],focusContext={state:{displayed:meta},step4:{setView:v=>navigation.push(['view',v])},autoLock(){},saveViewport(){},load:(...args)=>navigation.push(['load',...args])}
vm.createContext(focusContext);vm.runInContext('function focusNode(id){'+focusBody+'}',focusContext);focusContext.focusNode('A2')
ok(navigation[0][0]==='view'&&navigation[0][1]==='tree','existing storyline drill actually reveals the tree view')
ok(navigation[1][1]===meta&&navigation[1][2]==='A2','drill stays at displayed snapshot and global node ID')
ok(fs.readFileSync('static/next/index.html','utf8').includes('reader-links.js'),'main panel loads navigation asset')
console.log(JSON.stringify({checks,source:'DOM_fixture_not_browser',step4_model_calls:0,real_model_calls:0,worker_messages:0}))
