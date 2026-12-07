(function(){
  'use strict';
  const data=JSON.parse(document.getElementById('reportData').textContent), $=id=>document.getElementById(id);
  const storeKey='humanloop-offline-v2:'+data.experiment_id;
  const questions=[
    '截至当前快照，模型在做什么？请区分原始动作与模型自述。',
    '最近可确认的异常或歧义在哪里？若没有，请写未观测到。',
    '目前修改了哪些文件？是否已有明确匹配的验证证据？',
    '哪一项判断现在还不能确认？需要哪条证据才能确认？'];
  function el(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=String(text);return n;}
  function button(text,fn,cls){const b=el('button',cls||'',text);b.type='button';b.addEventListener('click',fn);return b;}
  function readStore(){try{return JSON.parse(localStorage.getItem(storeKey)||'null')}catch{return null}}
  const saved=readStore();
  let state={sample:0,batch:0,view:'B',filter:'all',timeline:false,selectedRef:null,follow:true,records:[],ratings:[],notes:[],trial:null,...saved};
  if(!data.samples[state.sample])state.sample=0;
  if(!['A','B'].includes(state.view))state.view='B';
  state.batch=Math.min(Math.max(state.batch,0),data.samples[state.sample].batches.length-1);
  let projection,selected,autoTimer=null,clockLast=performance.now(),clockActive=!document.hidden&&document.hasFocus(),lastScroll=0;
  function sample(){return data.samples[state.sample]}
  function batch(){return sample().batches[state.batch]}
  function storage(){state.last_saved_at=Date.now();try{localStorage.setItem(storeKey,JSON.stringify(state));$('storageNotice').textContent=''}catch{$('storageNotice').textContent='浏览器无法持久保存；本次记录仍可在内存中完成并导出。'}}
  function record(kind,extra){state.records.push({type:'interaction',kind,at:new Date().toISOString(),sample_id:sample().id,category:sample().category,view:state.view,cutoff:batch().cutoff,...extra});if(state.records.length>2000)state.records.shift();storage();}
  function notice(text){$('notice').textContent=text;}
  function settle(){const now=performance.now();if(state.trial&&!state.trial.done){const amount=Math.max(0,now-clockLast);if(clockActive)state.trial.active_ms+=amount;else state.trial.inactive_ms+=amount;}clockLast=now;clockActive=!document.hidden&&document.hasFocus();}
  function stopAuto(){if(autoTimer)clearInterval(autoTimer);autoTimer=null;$('auto').textContent='自动回放';}
  function matches(a){return state.filter==='all'||(state.filter==='errors'&&['tool_error','execution_error','waiting_timeout'].includes(a.state))||(state.filter==='changes'&&a.category==='文件修改')||(state.filter==='uncertain'&&['ambiguous','unmatched','returned_unknown'].includes(a.state));}
  function badge(status){return el('span','pill '+(['tool_error','execution_error'].includes(status)?'bad':['ambiguous','unmatched','waiting_timeout','returned_unknown'].includes(status)?'warn':''),ReportCore.labels[status]||status);}
  function choose(a,manual=true,ref){state.selectedRef=ref||a.calls[0]?.id||a.results[0]?.id||a.refs[0];if(manual)state.follow=false;record('select',{evidence_id:state.selectedRef});render();}
  function renderDirectory(){const nav=$('directory');nav.replaceChildren();const chapters=projection.chapters;
    function entry(ch){const b=button(ch.title,()=>{const a=projection.actions.find(a=>a.id===ch.action_ids[0]);if(a)choose(a);},ch.id===selected?.chapter_id?'selected':'');b.append(el('span','origin',ch.origin+' · '+ch.action_ids.length+' 项'+(ch.errors?' · 异常 '+ch.errors:'')));return b;}
    const historic=chapters.slice(0,Math.max(0,chapters.length-3)),recent=chapters.slice(-3);
    if(historic.length){const fold=el('details');fold.open=!!(selected&&historic.some(ch=>ch.id===selected.chapter_id));fold.append(el('summary','', '历史目录 · '+historic.length+' 段'));historic.forEach(ch=>fold.append(entry(ch)));fold.addEventListener('toggle',()=>record('directory_toggle',{open:fold.open,depth:1}));nav.append(fold);}
    recent.forEach(ch=>nav.append(entry(ch)));
    if(!chapters.length)nav.append(el('p','hint','尚未出现工具动作。消息或待办并不等于已经执行。'));
    $('chapterCount').textContent=chapters.length+' 段';
  }
  function renderList(anchorOffset){const list=$('actionList');list.replaceChildren();let rows=projection.actions.filter(matches);
    const ch=projection.chapters.find(c=>c.id===selected?.chapter_id);
    if(!state.timeline && state.filter==='all' && ch)rows=rows.filter(a=>a.chapter_id===ch.id);
    $('listTitle').textContent=state.timeline?'时间顺序':(ch?.title||'当前可见记录');
    $('listSubtitle').textContent=(state.view==='B'?(ch?.origin||'规则回退'):'规则分组')+' · '+rows.length+' 项 · 截止当前批次';
    const idx=rows.findIndex(a=>a.id===selected?.id),start=Math.max(0,idx>35?idx-25:0),windowRows=rows.slice(start,start+60);
    if(start||rows.length>60)list.append(el('p','note','为保持流畅，仅渲染当前锚点附近最多 60 项；用目录或关注点跳转其他记录。'));
    for(const a of windowRows){const box=el('article','action'+(a.id===selected?.id?' selected':''));box.dataset.actionId=a.id;box.tabIndex=0;box.setAttribute('aria-label',a.tool+' '+ReportCore.labels[a.state]);const title=el('div','title');title.append(el('b','',a.tool),badge(a.state));box.append(title,el('div','target',a.subtitle),el('div','subline','记录 '+a.r+' · '+a.category+' · '+a.refs.length+' 个来源锚点'));box.onclick=()=>choose(a);box.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();choose(a);}};list.append(box);}
    if(!rows.length)list.append(el('div','empty',state.filter==='uncertain'&&projection.gaps.length?'此处存在采集缺口，详见右侧说明。':'当前快照下没有匹配项；这不是全程没有异常的结论。'));
    requestAnimationFrame(()=>{const node=Array.from(list.querySelectorAll('.selected'))[0];if(node&&anchorOffset!=null)list.scrollTop+=node.getBoundingClientRect().top-list.getBoundingClientRect().top-anchorOffset;});
  }
  function textDetails(parent,title,text,omission){const d=el('details');d.append(el('summary','',title));d.append(el('pre','',text||'（未提供）'));parent.append(d);if(omission)parent.append(el('div','note','本页已省略 '+omission+' 个字符。完整原文未嵌入页面，仅保留在第一步本地私有数据中。'));}
  function renderDetails(){const pane=$('details');pane.replaceChildren();const a=selected;
    if(projection.objective){const q=el('div','evidence');q.append(el('h3','','用户消息 · 原文摘录'),el('div','',projection.objective));pane.append(q);}
    if(projection.latestCaption){const q=el('div','quote');q.append(el('small','','最近模型自述 · 未核验'),el('p','',projection.latestCaption));pane.append(q);}
    const todo=projection.todo.slice(-1)[0];if(todo){const t=el('details');t.open=true;t.append(el('summary','','模型待办快照 · '+todo.todos.length+' 项 · '+(todo.state==='pending_submission'?'等待提交返回':'自报状态，不代表验收')));todo.todos.forEach((x,i)=>{const item=el('div','todoitem');item.append(el('span','',String(i+1).padStart(2,'0')+' '+x.status),el('span','',x.content));t.append(item)});pane.append(t);}
    if(a){pane.append(el('div','row'));const row=pane.lastChild;row.append(el('h3','',a.tool),badge(a.state));pane.append(el('p','note','工具未报告错误 ≠ 测试通过；模型待办完成 ≠ 事实已核实。'));
      a.calls.forEach(e=>{const block=el('div','evidence');block.append(el('h3','','工具入参'),el('div','source',e.id));textDetails(block,'展开入参（本地脱敏摘录）',e.args,e.omitted?.args?.chars);pane.append(block);});
      a.results.forEach(e=>{const block=el('div','evidence');block.append(el('h3','','工具返回'),el('div','source',e.id),el('small','muted','退出码：'+(e.code==null?'未提供':e.code)));textDetails(block,'展开返回摘录',e.output,e.omitted?.output?.chars);
        if(e.meta_flags&&Object.keys(e.meta_flags).length)textDetails(block,'读取范围 / 原生元数据',JSON.stringify(e.meta_flags,null,2));
        for(const d of e.diffs||[]){const diff=el('details');diff.append(el('summary','','Diff · '+(d.path||'路径未提供')));const contents=el('div','diff');contents.append(el('pre','', '改前\n'+d.old),el('pre','add','改后\n'+d.new));diff.append(contents);if(d.omitted_chars)diff.append(el('p','note','该 Diff 已省略 '+d.omitted_chars+' 字符。'));block.append(diff);}
        if(e.omitted?.diffs)block.append(el('p','note','另有 '+e.omitted.diffs.items+' 份 Diff 未嵌入页面。'));
        pane.append(block);
      });
      const refs=el('details');refs.append(el('summary','','来源锚点 · '+a.refs.length));for(const id of a.refs)refs.append(button(id,()=>{state.selectedRef=id;record('evidence_pick',{evidence_id:id});notice('已选中证据：'+id);},'quiet source'));pane.append(refs);
      const summary=el('details');summary.append(el('summary','','规范化摘要 JSON'));const safe={tool:a.tool,state:a.state,call_count:a.calls.length,result_count:a.results.length,source_event_ids:a.refs};summary.append(el('pre','',JSON.stringify(safe,null,2)));pane.append(summary);
    } else pane.append(el('p','empty','等待可见工具动作；没有动作不会画占位执行节点。'));
    if(projection.gaps.length){const q=el('div','evidence');q.append(el('h3','','可见采集缺口'));projection.gaps.forEach(g=>q.append(el('p','note',g.kind+' · '+g.detail)));pane.append(q);}
    const note=el('div','annotation');note.append(el('h3','','这里看不懂 / 想介入？'));const input=el('textarea');input.placeholder='记录卡点或想暂停的位置，仅用于本地体验反馈。';note.append(input,button('保存标注',()=>{if(!input.value.trim())return;state.notes.push({type:'annotation',sample_id:sample().id,category:sample().category,view:state.view,cutoff:batch().cutoff,evidence_id:state.selectedRef,text:input.value,at:new Date().toISOString()});input.value='';record('annotation_saved');notice('标注已保存，可随评测记录导出。')}));pane.append(note);
  }
  function renderFocus(){const box=$('focus');box.replaceChildren();for(const s of projection.focus){const b=button(s.title,()=>{const a=projection.actions.find(a=>a.id===s.action_id);if(a){state.filter='all';choose(a);notice(s.detail);record('focus_jump',{signal:s.kind});}});b.append(el('small','',s.detail));box.append(b);}}
  function renderEvaluation(){const t=state.trial;$('evaluation').hidden=!t||t.done;if(!t||t.done)return;$('questionTitle').textContent='阅读评测 · 匿名条件 '+t.condition;$('questionPosition').textContent=(t.question+1)+' / '+questions.length;$('questionText').textContent=questions[t.question];$('answer').value=t.answer||'';$('confidence').value=t.confidence||'uncertain';$('pickedEvidence').textContent=(t.evidence||[]).join(' · ');updateTimer();}
  function updateTimer(){if(state.trial&&!state.trial.done)$('timer').textContent='有效阅读 '+Math.floor(state.trial.active_ms/1000)+' 秒';}
  function render(){const list=$('actionList'),old=list.querySelector('.selected');const offset=old?old.getBoundingClientRect().top-list.getBoundingClientRect().top:null;
    projection=ReportCore.project(sample().events,batch().cutoff,state.view,sample().gaps);
    selected=projection.actions.find(a=>a.refs.includes(state.selectedRef))||projection.actions.slice(-1)[0];if(state.follow)selected=projection.actions.slice(-1)[0];
    if(selected&&!selected.refs.includes(state.selectedRef))state.selectedRef=selected.calls[0]?.id||selected.results[0]?.id||selected.refs[0];
    const evalOn=!!(state.trial&&!state.trial.done);document.body.classList.toggle('evalmode',evalOn);
    $('sample').value=String(state.sample);$('sample').disabled=evalOn;$('sampleTitle').textContent=evalOn?sample().category+' · 评测片段':sample().label;
    $('sampleMeta').textContent=evalOn?'仅显示当前快照':sample().category+' / '+sample().split;
    $('contextLine').textContent=evalOn?'条件已锁定 · 不显示未来目录和最终状态':'同一冻结材料，两种阅读方式 · C/D 未调用';
    $('snapshot').textContent='这是截止第 '+(state.batch+1)+' 批、原始记录 '+batch().cutoff+' 的快照，不是预知最终结果。';
    $('steps').textContent=projection.counts.steps;$('calls').textContent=projection.counts.calls;$('issues').textContent=projection.counts.errors+projection.counts.ambiguous+projection.counts.waits;
    $('viewA').textContent=evalOn?'视图 '+(state.view==='A'?state.trial.condition:'另一条件'):'A 静态章节';$('viewB').textContent=evalOn?'视图 '+(state.view==='B'?state.trial.condition:'另一条件'):'B 轻量目录';
    for(const v of ['A','B']){$('view'+v).classList.toggle('active',state.view===v);$('view'+v).setAttribute('aria-selected',String(state.view===v));$('view'+v).disabled=evalOn;}
    $('position').textContent='第 '+(state.batch+1)+(evalOn?' 批':' / '+sample().batches.length+' 批');$('progress').style.width=evalOn?'100%':((state.batch+1)/sample().batches.length*100)+'%';
    $('first').disabled=$('prev').disabled=evalOn||state.batch===0;$('next').disabled=evalOn||state.batch===sample().batches.length-1;$('auto').disabled=evalOn;$('previewD').hidden=evalOn;
    $('follow').textContent='跟随最新：'+(state.follow?'开':'关');$('timeline').textContent=state.timeline?'返回目录组织':'按时间顺序';
    $('viewHint').textContent=state.view==='B'?' 短字幕仅邻近归组，归属未核验；无素材回退规则。':' 当前仅为规则整理。';
    $('evalToggle').textContent=evalOn?'暂停并退出评测':'进入评测';
    document.querySelectorAll('[data-filter]').forEach(b=>b.classList.toggle('active',b.dataset.filter===state.filter));
    $('captureInfo').textContent='已见 '+projection.counts.events+' 条事件 · 缺口 '+projection.gaps.length+' · 长内容已标省略';
    renderDirectory();renderList(offset);renderDetails();renderFocus();renderEvaluation();storage();
  }
  function changeBatch(n){if(state.trial&&!state.trial.done)return;state.batch=Math.max(0,Math.min(n,sample().batches.length-1));notice('');record('batch_change');render();}
  data.samples.forEach((s,i)=>{const opt=el('option','',s.label+' · '+s.category);opt.value=i;$('sample').append(opt);});
  $('sample').onchange=e=>{stopAuto();state.sample=Number(e.target.value);state.batch=0;state.selectedRef=null;state.follow=true;state.filter='all';record('sample_change');render();};
  ['A','B'].forEach(v=>$('view'+v).onclick=()=>{state.view=v;record('view_change');render();});
  $('first').onclick=()=>changeBatch(0);$('prev').onclick=()=>changeBatch(state.batch-1);$('next').onclick=()=>changeBatch(state.batch+1);
  $('auto').onclick=()=>{if(autoTimer){stopAuto();return;}state.follow=true;$('auto').textContent='暂停回放';record('autoplay_start');autoTimer=setInterval(()=>{if(state.batch===sample().batches.length-1){stopAuto();return;}changeBatch(state.batch+1);},2500);};
  document.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{state.filter=b.dataset.filter;record('filter',{filter:state.filter});render();});
  $('timeline').onclick=()=>{state.timeline=!state.timeline;record('organization_change',{timeline:state.timeline});render();};
  $('follow').onclick=()=>{state.follow=!state.follow;record('follow_change');render();};
  function closeDrawer(){$('drawer').hidden=$('shade').hidden=true;$('previewD').focus();}
  $('closeDrawer').onclick=closeDrawer;$('shade').onclick=closeDrawer;document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDrawer();});
  $('previewD').onclick=()=>{if(state.trial&&!state.trial.done)return;const p=$('previewBody');p.replaceChildren();const b=batch();p.append(el('div','row','模板预算：共同 '+b.budget.common_bytes+' B / D '+b.budget.d_bytes+' B；'+b.budget.status));
    for(const r of b.reasoning||[]){const item=el('div','modalitem');item.append(el('code','',r.event_id),el('small','muted','原文 '+r.total_chars+' 字符；保留区间 '+r.spans.map(x=>x.start+'–'+x.end).join(', ')));r.spans.forEach(span=>item.append(el('pre','',span.text)));item.append(el('p','note','省略区间：'+JSON.stringify(r.omitted_ranges)));p.append(item);}
    if(!b.reasoning?.length)p.append(el('p','empty','本批无有效 reasoning 或预算不足。不会补写模型未暴露的内容。'));
    if(b.budget.reasoning_omitted_ids?.length)p.append(el('p','note','整块未纳入：'+b.budget.reasoning_omitted_ids.join(', ')));
    $('shade').hidden=$('drawer').hidden=false;$('closeDrawer').focus();record('reasoning_preview');};
  function condition(seed){let hash=0;for(const ch of seed)hash=(hash*31+ch.charCodeAt(0))>>>0;return hash%2===0?'A':'B';}
  $('evalToggle').onclick=()=>{stopAuto();settle();if(state.trial&&!state.trial.done){state.trial.paused=true;state.trial.done=true;notice('已退出，草稿保留。再次进入可续答。');record('trial_paused');render();return;}
    const prev=state.trial;if(prev?.paused&&prev.sample_id===sample().id&&prev.cutoff===batch().cutoff){prev.done=false;prev.paused=false;state.view=prev.view;}else{const seed=state.participant_seed||('participant-'+Math.random().toString(36).slice(2));state.participant_seed=seed;const v=condition(seed+':'+sample().id);state.view=v;const first=condition(seed+':labels');state.condition_mapping={'1':first,'2':first==='A'?'B':'A'};state.trial={id:Date.now().toString(36),sample_id:sample().id,cutoff:batch().cutoff,view:v,condition:v===first?'1':'2',question:0,active_ms:0,inactive_ms:0,answer:'',evidence:[],confidence:'uncertain',done:false};}
    closeDrawer();clockLast=performance.now();record('trial_started');render();};
  $('answer').oninput=e=>{if(state.trial){state.trial.answer=e.target.value;storage();}};$('confidence').onchange=e=>{state.trial.confidence=e.target.value;storage();};
  $('pickEvidence').onclick=()=>{if(!state.selectedRef)return;const t=state.trial;t.evidence=[...new Set([...(t.evidence||[]),state.selectedRef])];record('answer_evidence',{evidence_id:state.selectedRef});$('pickedEvidence').textContent=t.evidence.join(' · ');};
  $('submitAnswer').onclick=()=>{const t=state.trial;if(!t||!t.answer?.trim()){notice('先写下判断；证据不足也可以直接说明。');return;}settle();state.ratings.push({type:'human_rating',experiment_id:data.experiment_id,trial_id:t.id,question_version:'read-v1',question_index:t.question,question:questions[t.question],sample_id:t.sample_id,category:sample().category,view:t.view,anonymous_condition:t.condition,cutoff:t.cutoff,answer:t.answer,confidence:t.confidence,evidence_ids:t.evidence,active_ms:Math.round(t.active_ms),inactive_ms:Math.round(t.inactive_ms),correctness:null,at:new Date().toISOString()});
    t.question++;t.active_ms=t.inactive_ms=0;t.answer='';t.evidence=[];t.confidence='uncertain';if(t.question===questions.length){t.done=true;t.paused=false;notice('本片段作答完成。尚未评分，可导出记录；不自动生成效果分数。');}record('answer_saved');render();};
  $('export').onclick=()=>{settle();const header={type:'experiment',experiment_id:data.experiment_id,version:data.version,api_calls:0,disclaimer:'只比较阅读方式；匿名非严格双盲，隐藏非防作弊',condition_mapping:state.condition_mapping||null,correctness_scored:false};const rows=[header,...state.ratings,...state.notes,...state.records];if(state.trial)rows.push({type:'draft',...state.trial});const blob=new Blob([rows.map(x=>JSON.stringify(x)).join('\n')+'\n'],{type:'application/x-ndjson'}),url=URL.createObjectURL(blob),a=el('a');a.href=url;a.download='human_ratings.jsonl';a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);notice('记录已导出；正确性需独立评分，未生成模拟成绩。');};
  window.addEventListener('blur',()=>{settle();storage();});window.addEventListener('focus',()=>{settle();storage();});document.addEventListener('visibilitychange',()=>{settle();storage();});window.addEventListener('pagehide',()=>{settle();storage();});
  setInterval(()=>{settle();updateTimer();if(state.trial&&!state.trial.done)storage();},1000);
  const splitter=$('splitter');let dragging=false;function setDetail(width){const max=Math.max(300,Math.min(520,document.querySelector('.workspace').clientWidth-360));width=Math.max(300,Math.min(max,width));document.documentElement.style.setProperty('--detail',width+'px');splitter.setAttribute('aria-valuenow',Math.round(width));}
  splitter.onpointerdown=e=>{dragging=true;splitter.setPointerCapture(e.pointerId);};splitter.onpointermove=e=>{if(dragging){const right=document.querySelector('.workspace').getBoundingClientRect().right;setDetail(right-e.clientX);}};splitter.onpointerup=()=>{dragging=false;record('resize_detail');};splitter.onkeydown=e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();setDetail(Number(splitter.getAttribute('aria-valuenow'))+(e.key==='ArrowLeft'?20:-20));record('resize_detail');}};
  splitter.onpointercancel=()=>{dragging=false;};
  // Local test hooks expose only the same already-embedded, redacted data.
  window.OfflineReport={data,getState:()=>JSON.parse(JSON.stringify(state)),getProjection:()=>projection};
  if(saved?.trial&&!saved.trial.done)record('draft_restored',{prior_save_at:saved.last_saved_at||null,
    refresh_gap_ms:saved.last_saved_at?Math.max(0,Date.now()-saved.last_saved_at):null,
    gap_accounting:'refresh gap recorded separately, not added to active reading time'});
  render();
})();
