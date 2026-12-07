// Minimal DOM fixture for handler tests, not a browser or a visual layout renderer.
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const [root,report]=process.argv.slice(2);
const html=fs.readFileSync(report,'utf8');
const payload=html.match(/<script type="application\/json" id="reportData">([\s\S]*?)<\/script>/)[1];
const backing=new Map(),downloads=[];
class Element{
  constructor(tag='div'){this.tagName=tag;this.children=[];this.className='';this._text='';this.hidden=false;this.disabled=false;this.value='';this.dataset={};this.style={setProperty:(k,v)=>{this.style[k]=v}};this.attributes={};this.listeners={};this.scrollTop=0;this.clientWidth=1200;
    this.classList={toggle:(name,on)=>{let classes=new Set(this.className.split(/\s+/).filter(Boolean));if(on==null)on=!classes.has(name);if(on)classes.add(name);else classes.delete(name);this.className=[...classes].join(' ');}};
  }
  append(...children){this.children.push(...children)}
  replaceChildren(...children){this.children=[];this._text='';this.append(...children)}
  set textContent(text){this._text=String(text);this.children=[]}
  get textContent(){return this._text+this.children.map(c=>typeof c==='string'?c:c.textContent).join('')}
  get lastChild(){return this.children.at(-1)}
  setAttribute(k,v){this.attributes[k]=String(v)}
  getAttribute(k){return this.attributes[k]}
  addEventListener(k,v){this.listeners[k]=v}
  querySelectorAll(selector){const result=[];for(const c of this.children)if(c instanceof Element){if(selector==='.'+c.className||selector.startsWith('.')&&c.className.split(/\s+/).includes(selector.slice(1)))result.push(c);result.push(...c.querySelectorAll(selector))}return result}
  querySelector(selector){return this.querySelectorAll(selector)[0]||null}
  getBoundingClientRect(){return {top:0,right:1200,width:1200,height:500}}
  focus(){}
  setPointerCapture(){}
  click(){if(this.disabled)return;if(this.tagName==='a')downloads.push(this.href);if(this.onclick)this.onclick({target:this});if(this.listeners.click)this.listeners.click({target:this})}
}
function runtime(storageBlocked=false){
  const nodes=new Map();for(const m of html.matchAll(/\bid="([a-zA-Z][\w-]*)"/g))nodes.set(m[1],new Element());
  for(const m of html.matchAll(/<\w+[^>]*\bid="([a-zA-Z][\w-]*)"[^>]*>([^<]*)/g))if(nodes.has(m[1]))nodes.get(m[1]).textContent=m[2];
  nodes.get('reportData').textContent=payload;
  const filters=['all','errors','changes','uncertain'].map(k=>{const e=new Element('button');e.dataset.filter=k;return e});
  const docListeners={},windowListeners={},clock={now:0},intervals=[];let outputBlob;
  const workspace=new Element(),document={body:new Element('body'),documentElement:new Element('html'),hidden:false,focused:true,
    hasFocus(){return this.focused},getElementById:id=>nodes.get(id),createElement:tag=>new Element(tag),
    querySelector:selector=>selector==='.workspace'?workspace:null,querySelectorAll:selector=>selector==='[data-filter]'?filters:[],
    addEventListener:(k,f)=>{docListeners[k]=f}};
  const context={console,document,performance:{now:()=>clock.now},Blob,Date,Map,Set,Math,JSON,
    localStorage:{getItem:k=>{if(storageBlocked)throw Error('blocked');return backing.get(k)||null},setItem:(k,v)=>{if(storageBlocked)throw Error('blocked');backing.set(k,v)}},
    URL:{createObjectURL:b=>{outputBlob=b;return 'blob:fixture'},revokeObjectURL:()=>{}},
    setInterval:(f,ms)=>{intervals.push({f,ms,active:true});return intervals.length},clearInterval:id=>{if(intervals[id-1])intervals[id-1].active=false},
    setTimeout:()=>1,requestAnimationFrame:f=>f()};
  context.window=context;context.addEventListener=(k,f)=>{windowListeners[k]=f};vm.createContext(context);
  vm.runInContext(fs.readFileSync(root+'/offline_trace/core.js','utf8'),context);
  vm.runInContext(fs.readFileSync(root+'/offline_trace/report_app.js','utf8'),context);
  return {context,nodes,filters,clock,document,windowListeners,docListeners,tick:()=>intervals.filter(t=>t.active&&t.ms===1000).forEach(t=>t.f()),output:()=>outputBlob};
}
(async()=>{
  let r=runtime(),api=r.context.OfflineReport;
  assert(api.getProjection().counts.steps>=0);assert.strictEqual(r.nodes.get('auto').textContent,'自动回放');
  const before=api.getState().selectedRef,cutoff=api.getProjection().cutoff;r.nodes.get('viewA').click();
  assert.strictEqual(api.getState().selectedRef,before);assert.strictEqual(api.getProjection().cutoff,cutoff);
  r.nodes.get('next').click();assert(api.getProjection().cutoff>cutoff);r.nodes.get('prev').click();assert.strictEqual(api.getProjection().cutoff,cutoff);
  r.nodes.get('previewD').click();assert.strictEqual(r.nodes.get('drawer').hidden,false);r.nodes.get('closeDrawer').click();
  r.nodes.get('evalToggle').click();assert(api.getState().trial&&!api.getState().trial.done);assert(r.nodes.get('sample').disabled);assert(r.nodes.get('viewA').disabled);assert(r.nodes.get('previewD').hidden);
  r.clock.now=1000;r.tick();r.document.focused=false;r.windowListeners.blur();r.clock.now=5000;r.tick();r.document.focused=true;r.windowListeners.focus();r.clock.now=7000;r.tick();
  assert.strictEqual(api.getState().trial.active_ms,3000);assert.strictEqual(api.getState().trial.inactive_ms,4000);
  r.nodes.get('answer').oninput({target:{value:'Synthetic answer: evidence insufficient'}});r.nodes.get('pickEvidence').click();
  const evidence=api.getState().trial.evidence;assert(evidence.length);
  r.nodes.get('submitAnswer').click();assert.strictEqual(api.getState().ratings.length,1);assert.strictEqual(api.getState().ratings[0].correctness,null);
  r.nodes.get('answer').oninput({target:{value:'Draft survives refresh'}});
  r=runtime();api=r.context.OfflineReport;assert.strictEqual(r.nodes.get('answer').value,'Draft survives refresh');
  r.nodes.get('evalToggle').click();assert(api.getState().trial.paused);r.nodes.get('evalToggle').click();assert(!api.getState().trial.done);assert.strictEqual(r.nodes.get('answer').value,'Draft survives refresh');
  r.nodes.get('export').click();const lines=(await r.output().text()).trim().split('\n').map(JSON.parse);assert(lines.some(l=>l.type==='human_rating'));assert(lines.some(l=>l.type==='draft'));assert(lines[0].condition_mapping);
  const blocked=runtime(true);assert(blocked.nodes.get('storageNotice').textContent.includes('无法'));blocked.nodes.get('export').click();assert(blocked.output());
  console.log(JSON.stringify({ok:true,harness:'unit DOM fixture, not browser visual verification',checks:['initial render','anchor retained A/B','forward/back prefix','D drawer','evaluation locks','focus accounting','evidence choice','answer save','refresh restore','resume draft','JSONL export','storage failure fallback'],exported_lines:lines.length}));
})().catch(e=>{console.error(e.stack);process.exitCode=1});
