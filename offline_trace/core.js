/* One pure projection engine shared by browser and Node parity tests. */
(function (root) {
  'use strict';
  const labels = {declared:'仅声明调用', pending:'等待工具返回', returned_no_error:'工具未报错', returned_unknown:'返回状态未知',
    execution_error:'命令退出异常', tool_error:'工具报告异常', waiting_timeout:'等待审批超时', ambiguous:'关联歧义', unmatched:'未匹配调用',
    cancelled:'已取消', denied:'准入被拒'};
  const errorStates = new Set(['execution_error','tool_error']);
  function status(a) {
    if (a.calls.length > 1 || a.results.length > 1) return 'ambiguous';
    if (!a.results.length) return a.calls.length ? 'pending' : 'declared';
    if (!a.calls.length) return 'unmatched';
    const e = a.results[0];
    if (/hl_wait_decision/.test(a.tool) && /timed?\s*out|timeout/i.test(e.output || '')) return 'waiting_timeout';
    if (['cancelled','canceled'].includes(e.meta_flags?.status)) return 'cancelled';
    if (['denied','rejected'].includes(e.meta_flags?.status)) return 'denied';
    if (Number.isInteger(e.code) && e.code !== 0) return 'execution_error';
    if (e.error === true) return 'tool_error';
    return e.error === false || e.code === 0 ? 'returned_no_error' : 'returned_unknown';
  }
  function category(a) {
    if (a.tool === 'todo_write') return '待办规划';
    if (/^(read|glob|grep|search|ls)$/.test(a.tool)) return '读取与检索';
    if (/^(write|edit|apply_patch|delete)$/.test(a.tool)) return '文件修改';
    if (/ask_user|hl_wait_decision/.test(a.tool)) return '人工交互';
    if (/^(pwsh|bash|shell|exec_command)$/.test(a.tool)) return /\b(pytest|unittest|npm test|vitest|jest)\b/.test(a.command) ? '验证相关命令' : '命令执行';
    return '其他工具';
  }
  function project(events, cutoff, view, gaps) {
    const visible = events.filter(e => e.r <= cutoff), grouped = new Map(), eventMap = new Map(visible.map(e=>[e.id,e]));
    for (const e of visible) {
      if (!['tool/call','tool/result','tool_declaration'].includes(e.k)) continue;
      const key = e.cid ? JSON.stringify([e.turn,e.cid]) : e.id;
      if (!grouped.has(key)) grouped.set(key,{id:'action:'+key, calls:[], results:[], declarations:[], r:e.r, last:e.r, refs:[]});
      const a=grouped.get(key); a.last=Math.max(a.last,e.r); a.refs.push(e.id);
      a[e.k==='tool/call'?'calls':e.k==='tool/result'?'results':'declarations'].push(e);
    }
    const actions=[];
    for (const a of grouped.values()) {
      const source=a.calls[0] || a.declarations[0] || a.results[0];
      a.tool=source.tool || 'unknown'; a.target=a.calls[0]?.target || a.results[0]?.target || '';
      a.command=a.calls[0]?.command || ''; a.state=status(a); a.category=category(a);
      a.subtitle=(a.target || a.command || a.tool).replace(/\s+/g,' ').slice(0,150);
      a.output=a.results[0]?.output || ''; a.diffFiles=[...new Set(a.results.flatMap(e=>(e.diffs||[]).map(d=>d.path)))];
      a.id='a:'+source.id; // ID remains tied to source evidence, never a generated interpretation.
      actions.push(a);
    }
    actions.sort((a,b)=>a.r-b.r || a.id.localeCompare(b.id));
    const todo=[];
    for(const e of visible) if(e.k==='todo/write') todo.push({r:e.r,id:e.id,todos:e.todos||[],state:'native',refs:[e.id]});
    for(const a of actions) if(a.tool==='todo_write' && a.calls[0]?.todos) {
      const c=a.calls[0], accepted=a.state==='returned_no_error';
      todo.push({r:accepted?Math.max(c.r,a.results[0].r):c.r,id:c.id,todos:c.todos,
        state:accepted?'model_submitted':a.state==='pending'?'pending_submission':'unconfirmed', refs:a.refs});
    }
    todo.sort((a,b)=>a.r-b.r);
    // Native snapshots and tool submissions are different evidence sources. Collapse only
    // consecutive identical content for reading, retaining all refs, not claiming a shared call ID.
    const compactTodo=[];
    for(const item of todo){
      const previous=compactTodo.at(-1);
      if(previous && JSON.stringify(previous.todos)===JSON.stringify(item.todos)){
        previous.refs=[...new Set([...previous.refs,...item.refs])];
        previous.source_snapshots.push({id:item.id,r:item.r,state:item.state});
        if(item.state==='native'){previous.id=item.id;previous.state='native';}
        else if(previous.state!=='native')previous.state=item.state;
      }else compactTodo.push({...item,source_snapshots:[{id:item.id,r:item.r,state:item.state}]});
    }
    todo.splice(0,todo.length,...compactTodo);
    const anchors=[];
    if(view==='B') {
      for(const e of visible) if(e.k==='model_text' && e.text?.trim()) anchors.push({r:e.r,step:e.step,id:e.id,title:e.text.trim().split(/\n/)[0].slice(0,110),origin:'模型自述'});
      for(const t of todo) if(t.state!=='pending_submission' && t.state!=='unconfirmed') {
        const active=t.todos.find(x=>x.status==='in_progress') || t.todos.find(x=>x.status!=='completed') || t.todos[0];
        anchors.push({r:t.r,id:t.id,title:active?.content || '模型提交了待办清单',origin:'模型待办快照'});
      }
      anchors.sort((a,b)=>a.r-b.r || (a.origin==='模型待办快照'?1:-1));
    }
    const chapters=[];
    for(const a of actions) {
      let anchor=null;
      if(view==='B') for(const x of anchors) if(x.r<=a.r) anchor=x; else break;
      if(anchor?.origin==='模型自述' && (a.r-anchor.r>80 || (Number.isInteger(anchor.step) && Number.isInteger(a.calls[0]?.step) && a.calls[0].step-anchor.step>8))) anchor=null;
      const key=anchor?'b:'+anchor.id:'static:'+a.category;
      let chapter=chapters[chapters.length-1];
      // Contiguous static sections don't merge across a different category or caption boundary.
      if(!chapter || chapter.key!==key) {
        chapter={id:'chapter:'+a.id,key,title:anchor?.title || a.category,origin:anchor?.origin || '规则分组',
                 refs:anchor?[anchor.id]:[],action_ids:[],r:a.r,errors:0,uncertain:0};chapters.push(chapter);
      }
      chapter.action_ids.push(a.id);chapter.refs.push(...a.refs);
      chapter.errors+=errorStates.has(a.state)?1:0;
      chapter.uncertain+=['ambiguous','unmatched','waiting_timeout','returned_unknown'].includes(a.state)?1:0;
      a.chapter_id=chapter.id;
    }
    const signals=[], changes=new Map(); let streak=[];
    const completed=actions.filter(a=>a.results.length===1).sort((a,b)=>a.results[0].r-b.results[0].r);
    for(const a of completed) {
      if(errorStates.has(a.state)) {
        const signature=(a.output.split('\n').find(l=>/error|fail|exception/i.test(l))||a.output||a.state)
          .replace(/[0-9]+/g,'#').slice(0,150);
        if(streak.length && streak[0].signature!==signature) streak=[];
        streak.push({id:a.id,signature});
        if(streak.length===3) signals.push({kind:'same_error',title:'同类工具异常连续出现 3 次',detail:'仅按显式异常与输出签名聚合，不代表已识别根因。',action_id:a.id,r:a.last,refs:streak.map(x=>x.id)});
      } else streak=[];
      if(a.category==='文件修改' && a.calls.length===1 && a.target) {
        const item=changes.get(a.target)||{last:a,failedEdits:[]}; item.last=a;
        if(errorStates.has(a.state)) item.failedEdits.push(a.id);
        changes.set(a.target,item);
      }
    }
    for(const [path,change] of changes) {
      if(change.failedEdits.length>=3) signals.push({kind:'edit_failure',title:'同一文件修改多次报告异常',detail:path+'；这是显式修改失败次数，不推断路线在打转。',action_id:change.last.id,r:change.last.last,refs:change.failedEdits});
      const verified=actions.some(a=>a.r>change.last.last && a.category==='验证相关命令' && a.state==='returned_no_error' && a.command.includes(path));
      if(!verified) signals.push({kind:'unverified_edit',title:'修改后未见明确匹配验证',detail:path+'；可能未采集到，或无法从命令确认覆盖。不是断言没有测试。',action_id:change.last.id,r:change.last.last,refs:[change.last.id]});
      let edit=null,rounds=[];
      for(const a of actions) {
        if(a.category==='文件修改'&&a.target===path)edit=a;
        else if(edit&&errorStates.has(a.state)&&a.command.includes(path)){
          rounds.push({edit:edit.id,failed:a.id});edit=null;
        }
      }
      if(rounds.length>=3)signals.push({kind:'edit_fail_rounds',title:'同文件修改后，多轮关联命令报告异常',detail:path+'；仅按命令中显式路径匹配，不证明修改导致异常。',action_id:rounds.at(-1).failed,r:change.last.last,refs:rounds.flatMap(x=>[x.edit,x.failed])});
    }
    for(const a of actions) if(a.state==='ambiguous') signals.push({kind:'ambiguous',title:'同一调用存在多条候选关联',detail:'保留全部记录，不挑一个当成最终真值。',action_id:a.id,r:a.last,refs:[a.id]});
    const priority={ambiguous:0,same_error:1,edit_fail_rounds:1,edit_failure:2,unverified_edit:3};
    signals.sort((a,b)=>(priority[a.kind]??9)-(priority[b.kind]??9)||b.r-a.r);
    const visibleGaps=(gaps||[]).filter(g=>(g.record_index??g.visible_at??Infinity)<=cutoff);
    return {actions,chapters,todo,focus:signals.slice(0,3),signals,gaps:visibleGaps,
      counts:{steps:new Set(visible.filter(e=>e.k==='step/start').map(e=>[e.turn,e.step].join(':'))).size,
        calls:visible.filter(e=>e.k==='tool/call').length,errors:actions.filter(a=>errorStates.has(a.state)).length,
        ambiguous:actions.filter(a=>a.state==='ambiguous'||a.state==='unmatched').length,
        waits:actions.filter(a=>a.state==='waiting_timeout').length,events:visible.length},
      cutoff,view,objective:visible.find(e=>e.k==='user/message')?.text||'',
      latestCaption:visible.filter(e=>e.k==='model_text').slice(-1)[0]?.text||'',
      visibleIds:visible.map(e=>e.id)};
  }
  const api={project,labels,errorStates:[...errorStates]};
  root.ReportCore=api;
  if(typeof module!=='undefined') module.exports=api;
})(typeof globalThis!=='undefined'?globalThis:this);
