'use strict';
globalThis.SessionTrace={mount(api,notify){
 const e=(tag,text,cls)=>{const x=document.createElement(tag);if(text!==undefined)x.textContent=text;if(cls)x.className=cls;return x;};
 const panel=e('section',undefined,'session-trace-detail');panel.id='session-trace-detail';panel.hidden=true;document.querySelector('#canvas-workbench').before(panel);
 const heading=e('div',undefined,'trace-session-heading'),head=e('h2','≋　会话轨迹'),count=e('small');heading.append(head,count);
 const toolbar=e('div',undefined,'timeline-filter-bar review-timeline-toolbar');
 const organize=e('button','✦ 整理轨迹','timeline-organize-btn');organize.type='button';organize.onclick=()=>openOrganizer();toolbar.append(organize,e('span','', 'timeline-tabs-sep'));
 let mode='raw',filter='all',session=null,events=[],cards=[],family={nodes:[]},snapshot=null,history={jobs:[],reviews:[]},selected=null,reviewId=null,signature='',fetching=false,refreshAt=0,visible=false;
 const tabs={};for(const [key,label]of [['semantic','语义整理'],['static','静态压缩'],['raw','原始请求']]){const b=e('button',label,'timeline-filter-chip');b.type='button';b.onclick=()=>{mode=key;draw();};tabs[key]=b;toolbar.append(b);}
 const filterbar=e('div',undefined,'timeline-filter-bar'),timeline=e('div',undefined,'timeline'),review=e('div',undefined,'review-timeline-view'),detail=e('div',undefined,'trace-request-detail'),capture=e('p',undefined,'trace-capture-note');
 const logs=e('details',undefined,'runtime-logs');logs.append(e('summary','客户端运行日志（最近30条预览；导出保留已采集记录）'));const logbody=e('pre');logs.append(logbody);
 panel.append(heading,toolbar,filterbar,timeline,review,detail,capture,logs);
 const branchbar=e('div',undefined,'trace-branch-actions');for(const [label,fn]of [['⇄ 分支对比',()=>openComparison()],['⇩ 分支族分析包',()=>downloadFamily()],['⑂ 分支全景',()=>openPanorama()]]){const b=e('button',label);b.type='button';b.onclick=fn;branchbar.append(b);}document.querySelector('#session-reading-toolbar').append(branchbar);
 let serviceBase='';
 async function traceFetch(path,body){const token=localStorage.getItem('hlb_token')||'',options={method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json',...(token?{'X-HLB-Token':token}:{})},...(body===undefined?{}:{body:JSON.stringify(body)})};const attemptBase=serviceBase;let r=await fetch(attemptBase+path,options);if(r.status===404&&!attemptBase){serviceBase='http://127.0.0.1:8779';r=await fetch(serviceBase+path,options);}return r;}
 async function traceAPI(path,body){const r=await traceFetch(path,body),data=await r.json();if(!r.ok)throw Error(data.error||'HTTP '+r.status);return data;}
 const request=(suffix,body)=>traceAPI('/api/trace-ui/'+encodeURIComponent(session.session_id)+'/'+suffix,body);
 const button=(text,fn,cls='')=>{const b=e('button',text,cls);b.type='button';b.onclick=fn;return b;};
 function dialog(title,cls='trace-dialog'){const d=e('dialog',undefined,cls),h=e('div',undefined,'trace-dialog-heading');h.append(e('h2',title),button('关闭 ×',()=>d.close()));d.append(h);document.body.append(d);d.onclose=()=>d.remove();d.showModal();return d;}
 function draw(){
  for(const [key,b]of Object.entries(tabs)){b.classList.toggle('active',key===mode);b.setAttribute('aria-pressed',String(key===mode));}
  const raw=snapshot?.projection?.raw||[],rows=mode==='static'?snapshot?.projection?.static||[]:raw;
  count.textContent=`共 ${raw.length} 条已采集记录 · 准入与返回分别可追溯`;
  capture.textContent=snapshot?.projection?.capture_note||'正在读取本任务已采集轨迹…';
  filterbar.hidden=timeline.hidden=mode==='semantic';review.hidden=mode!=='semantic';detail.hidden=mode==='semantic';
  filterbar.replaceChildren();timeline.replaceChildren();review.replaceChildren();timeline.classList.toggle('is-static',mode==='static');
  if(mode==='semantic'){drawSemantic();return;}
  const defs=[['all','全部',rows.length],['cards','检查点',rows.filter(r=>r.status==='card').length],['failed','工具失败',rows.filter(r=>r.status==='failed').length],['timeout','等待超时',rows.filter(r=>r.status==='timeout').length]];
  const tools=new Map();for(const r of rows)if(r.kind==='hook_pre'||r.kind==='hook_post')tools.set(r.tool,(tools.get(r.tool)||0)+1);
  for(const [name,n]of tools)defs.push(['tool:'+name,name,n]);
  for(const [key,label,n]of defs){const b=button(label+' ('+n+')',()=>{filter=key;draw();},'timeline-filter-chip'+(key===filter?' active':'')+(key==='cards'?' is-card':key==='failed'?' is-failed':''));filterbar.append(b);}
  const shown=rows.filter(r=>filter==='all'||filter==='cards'&&r.status==='card'||filter===r.status||filter.startsWith('tool:')&&r.tool===filter.slice(5));
  if(!shown.length)timeline.append(e('p','当前筛选没有已采集记录。','trace-empty'));
  for(const [i,r]of shown.entries()){
   if(mode==='static'){const box=e('details',undefined,'review-session-entry');box.append(e('summary',`${String(i+1).padStart(2,'0')} · ${r.tool} · ${r.state}${r.count>1?' · '+r.count+'条同类记录折叠':''}`),e('pre',r.excerpt||JSON.stringify(r.payload,null,2)),button('查看原始步骤',()=>openEvidence(r.source_event_ids)));timeline.append(box);continue;}
   const b=button('',()=>{selected=r.id;showRecord(r);for(const x of timeline.querySelectorAll('.turn-button'))x.classList.toggle('active',x===b);},'turn-button'+(r.id===selected?' active':''));
   b.append(e('strong',`↳ ${String(i+1).padStart(2,'0')} · ${r.tool}`),e('small',r.state+(r.count>1?' · 折叠 '+r.count+' 条':'')));b.title=r.title||r.tool;timeline.append(b);
  }
  const chosen=shown.find(r=>r.id===selected);if(chosen)showRecord(chosen);else{detail.replaceChildren();detail.append(e('p','选择上方任意记录查看调用、结果与原始事件。','trace-empty'));}
  logbody.textContent=JSON.stringify(events.slice(-30),null,2);
 }
 function showRecord(r){
  detail.replaceChildren(e('h3',r.tool+' · '+r.state),e('p',(r.ts?new Date(r.ts).toLocaleString('zh-CN')+' · ':'')+r.source_event_ids.join(' / ')));
  if(r.excerpt)detail.append(e('pre',r.excerpt));
  const raw=e('details');raw.append(e('summary','原始事件 JSON（已采集字段）'),e('pre',JSON.stringify(events.filter(x=>r.source_event_ids.includes(x.event_id)),null,2)));detail.append(raw);
 }
 function drawSemantic(){
  const jobs=history.jobs||[],job=jobs.at(-1);if(job){const names={preparing:'正在准备冻结输入',running:'审核模型整理中',succeeded:'整理完成',failed:'整理失败',cancelled:'已取消',interrupted:'服务重启，整理已中断'};review.append(e('p',(names[job.status]||job.status)+(job.error?'：'+job.error:''),'trace-job-status'));if(['preparing','running'].includes(job.status))review.append(button('取消本次整理',async()=>{try{await request('cancel',{job_id:job.id});await load(true);}catch(err){notify(err.message);}}));}
  const reviews=history.reviews||[];
  if(!reviews.length){review.append(e('p','尚无语义整理结果。点击「整理轨迹」选择范围和模型后生成；不会自动调用模型。','trace-empty'));return;}
  const pick=e('select');pick.setAttribute('aria-label','选择语义整理版本');for(const r of reviews)pick.append(new Option(new Date(r.created_at*1000).toLocaleString('zh-CN')+' · 截止 '+r.cutoff_sequence,r.id));
  const record=reviews.find(r=>r.id===reviewId)||reviews.at(-1);reviewId=record.id;pick.value=record.id;pick.onchange=()=>{reviewId=pick.value;draw();};review.append(pick);
  const banner=e('div',undefined,'review-stage-banner');banner.append(e('span',`本任务 · 记录 ${record.after_seq+1}—${record.cutoff_sequence}`,'review-stage-label'),e('p',record.result.stage_summary.overview,'review-stage-text'));review.append(banner);
  review.append(e('small',`${record.model} · 模型观点，非审批决定 · Token：${record.usage?JSON.stringify(record.usage):'未返回'}`));
  for(const [key,label]of [['progress','有效进展'],['problems','问题 / 卡点'],['missing','尚缺核验']])if(record.result.stage_summary[key])review.append(e('p',label+'：'+record.result.stage_summary[key]));
  for(const step of record.result.semantic_steps){const tone=({'有效推进':'progress','正常探索':'explore','绕远低效':'inefficient','走偏或出错':'wrong'})[step.verdict]||'explore';const box=e('section',undefined,'review-step verdict-'+tone),tags=e('div',undefined,'review-step-tags');tags.append(e('span',step.category,'review-tag tag-category'),e('span',step.verdict,'review-tag tag-verdict tag-verdict-'+tone));if(step.badge)tags.append(e('span',step.badge,'review-tag tag-badge-info'));box.append(e('h4',step.title,'review-step-title'),tags,e('p',step.comment,'review-step-comment'),button('查看 '+step.source_event_ids.length+' 个原始步骤',()=>openEvidence(step.source_event_ids)));review.append(box);}
 }
 function openEvidence(ids){const d=dialog('原始证据 · '+ids.join(' / '));for(const ev of events.filter(e=>ids.includes(e.event_id))){const box=e('section');box.append(e('h3',ev.event_id+' · '+ev.type),e('pre',JSON.stringify(ev,null,2)));d.append(box);}}
 async function load(force=false){
  if(!session?.session_id||fetching||!force&&Date.now()-refreshAt<4500)return;fetching=true;const sid=session.session_id;
  try{const [snap,h]=await Promise.all([request('snapshot'),request('history')]);if(sid!==session?.session_id)return;const nextSignature=JSON.stringify([snap.input_hash,h.jobs,h.reviews.map(r=>r.id)]),changed=nextSignature!==signature;snapshot=snap;history=h;refreshAt=Date.now();signature=nextSignature;if(changed)draw();}
  catch(err){if(sid===session?.session_id){capture.textContent='读取轨迹整理接口失败：'+err.message;notify(capture.textContent);}}
  finally{fetching=false;}
 }
 async function openOrganizer(){
  if(!session?.session_id){notify('请先选择真实任务');return;}
  const d=dialog('整理轨迹 · 只读语义审核'),note=e('p','只整理已采集记录，不修改任务、不审批放行，也不向执行模型注入结果。');d.append(note);
  const config=await traceAPI('/api/trace-ui/config').catch(err=>{notify(err.message);return null;});if(!config)return;
  const field=(label,value,type='text')=>{const l=e('label',label),i=e('input');i.type=type;i.value=value||'';i.setAttribute('aria-label',label);l.append(i);d.append(l);return i;};
  const protocol=e('select');protocol.setAttribute('aria-label','整理模型协议');protocol.append(new Option('OpenAI Chat Completions','openai'),new Option('Anthropic Messages','anthropic'));protocol.value=config.protocol;d.append(e('label','模型协议'),protocol);
  const url=field('模型 API 地址',config.url),model=field('模型名称',config.model),key=field('API Key（同地址留空保留，换地址需重新填写）','','password');key.placeholder=config.has_api_key?'已保存；不回显密钥':'可留空（本地代理）';
  const after=field('起点之后的序号（不含）',0,'number'),through=field('终点序号（含）',snapshot?.cutoff||Math.max(...events.map(x=>x.seq),0),'number');
  const status=e('p','配置保存在本机；仅点击下方开始后向该模型发送所选轨迹。');d.append(status);
  const go=button('保存配置并开始整理',async()=>{go.disabled=true;try{await traceAPI('/api/trace-ui/config',{url:url.value,model:model.value,api_key:key.value,protocol:protocol.value});await request('organize',{after_seq:Number(after.value),through_seq:Number(through.value),request_id:crypto.randomUUID()});d.close();mode='semantic';await load(true);notify('已提交语义整理任务；完成后显示结果。');}catch(err){status.textContent='整理未启动：'+err.message;go.disabled=false;}});d.append(go);
 }
 async function familyData(){if(!session?.session_id)throw Error('请先选择任务');return request('family');}
 async function openComparison(){
  try{const f=await familyData(),d=dialog('分支对比','trace-dialog trace-wide-dialog');
   if(f.nodes.length<2){d.append(e('p','当前分支族只有一条路线。已有存档可从顶栏「从存档接续」创建独立分支；此处不生成示例分支。'));return;}
   const left=e('select'),right=e('select');left.setAttribute('aria-label','左侧分支');right.setAttribute('aria-label','右侧分支');for(const n of f.nodes){left.append(new Option(n.title+' · '+n.session_id,n.session_id));right.append(new Option(n.title+' · '+n.session_id,n.session_id));}left.value=session.session_id;right.value=f.nodes.find(n=>n.session_id!==session.session_id).session_id;
   const result=e('div',undefined,'branch-comparison-grid');let revision=0;
   async function compare(){const rev=++revision;try{const rows=await Promise.all([left.value,right.value].map(id=>traceAPI('/api/trace-ui/'+id+'/snapshot')));if(!d.open||rev!==revision)return;result.replaceChildren();for(const x of rows){const box=e('section'),s=x.session,w=s.workflow;box.append(e('h3',s.title),e('p','状态：'+(s.lifecycle||'未提供')),e('p','来源：'+(s.parent_session_id||'主线')+' / '+(s.parent_checkpoint_id||'无')),e('p',`记录 ${x.events.length} 条 · 检查点 ${x.cards.length} 个`),e('p','规划：'+(w?'v'+w.revision+' / 窗口 '+w.window:'未提交')));
   for(const c of x.cards){const row=e('details');row.append(e('summary',c.card_id+' · '+c.title),e('p','模型声明：'+(c.claimed_outcome||'未提供')),e('p','指导：'+(c.decision?.guidance||'无')));for(const p of c.objective_evidence?.workspace_diff?.patches||[])row.append(e('pre',p.path+'\n'+(p.diff||'无可用文本Diff')));box.append(row);}result.append(box);}}catch(err){notify(err.message);}}
   left.onchange=right.onchange=compare;d.append(left,right,result);await compare();
  }catch(err){notify('分支对比失败：'+err.message);}
 }
 async function openPanorama(){
  try{const f=await familyData(),d=dialog('分支全景','trace-dialog trace-wide-dialog');d.append(e('p',`共 ${f.nodes.length} 条路线 · 只读查看，不会启动或切换观测任务。`));
   const view=e('div',undefined,'family-map-viewport'),world=e('div'),mini=e('div',undefined,'family-map-mini');view.append(world);d.append(view,mini);world.style.position='absolute';world.style.transformOrigin='0 0';
   const nodes=f.nodes.map(n=>({id:n.session_id,...n})),edges=nodes.filter(n=>n.parent_session_id).map(n=>({source:n.parent_session_id,target:n.id,relation:'fork'}));
   const map=CardCanvas.mount({viewport:view,world,minimap:mini,renderNode:n=>{const box=e('article',undefined,'canvas-node card-flow-node'),b=e('button',undefined,'canvas-node-select');b.append(e('strong',n.title,'canvas-node-title'),e('small',n.parent_checkpoint_id?'从 '+n.parent_checkpoint_id+' 分叉':'主线'),e('small',n.session_id));box.append(b);return box;},onSelect:id=>{map.select(id);const n=nodes.find(n=>n.id===id);notify(n.title+' · '+id);}});map.setGraph(nodes,edges,session.session_id);map.fit();
  }catch(err){notify('分支全景失败：'+err.message);}
 }
 async function downloadFamily(){try{const r=await traceFetch('/api/trace-ui/'+session.session_id+'/family.zip');if(!r.ok)throw Error((await r.json()).error);const url=URL.createObjectURL(await r.blob()),a=e('a');a.href=url;a.download='humanloop-family-'+session.session_id+'.zip';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);notify('分支族分析包已生成；只含已采集记录，不调用模型。');}catch(err){notify('导出失败：'+err.message);}}
 // 轨迹与画布不再抢同一块 DOM：指导审批面板常驻节点检查器，不再被搬进轨迹视图。
 return {setVisible(value){const entering=value&&!visible;visible=value;panel.hidden=!value;
  if(entering)load(true);},update(s,ev,cs,f){const changed=session?.session_id!==s.session_id;session=s;events=ev;cards=cs;family=f;if(changed){snapshot=null;history={jobs:[],reviews:[]};refreshAt=0;selected=null;reviewId=null;signature='';}branchbar.hidden=!s.session_id;if(visible)load();},openComparison,openPanorama};
}};
