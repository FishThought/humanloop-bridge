/* Pure graph projection and layout; no network, execution, or source mutation. */
'use strict';
(function(root){
  function layout(nodes,edges){
    const ids=new Set(nodes.map(n=>n.id)),order=new Map(nodes.map((n,i)=>[n.id,i]));
    const incoming=new Map(nodes.map(n=>[n.id,[]])),outgoing=new Map(nodes.map(n=>[n.id,[]]));
    const valid=edges.filter(e=>ids.has(e.source)&&ids.has(e.target)&&e.source!==e.target);
    valid.forEach(e=>{incoming.get(e.target).push(e.source);outgoing.get(e.source).push(e.target);});
    const degree=new Map(nodes.map(n=>[n.id,incoming.get(n.id).length])),rank=new Map(nodes.map(n=>[n.id,0]));
    const queue=nodes.filter(n=>degree.get(n.id)===0).map(n=>n.id);let cursor=0;
    while(cursor<queue.length){const id=queue[cursor++];for(const to of outgoing.get(id)){rank.set(to,Math.max(rank.get(to),rank.get(id)+1));degree.set(to,degree.get(to)-1);if(!degree.get(to))queue.push(to);}}
    const cyclic=nodes.filter(n=>degree.get(n.id)>0).map(n=>n.id);
    let fallback=Math.max(0,...rank.values());for(const id of cyclic)rank.set(id,++fallback);
    const columns=new Map();for(const n of nodes){const col=rank.get(n.id);if(!columns.has(col))columns.set(col,[]);columns.get(col).push(n);}
    const maxRows=Math.max(1,...[...columns.values()].map(col=>col.length)),positions=new Map();
    for(const [col,members] of [...columns].sort((a,b)=>a[0]-b[0])){
      members.sort((a,b)=>{
        const average=id=>{const ys=incoming.get(id).map(p=>positions.get(p)?.y).filter(y=>y!==undefined);return ys.length?ys.reduce((s,v)=>s+v,0)/ys.length:order.get(id)*158;};
        return average(a.id)-average(b.id)||order.get(a.id)-order.get(b.id);
      });
      members.forEach((n,row)=>positions.set(n.id,{x:72+col*330,y:72+((maxRows-members.length)/2+row)*158,w:238,h:100}));
    }
    return {positions,width:Math.max(560,...[...positions.values()].map(p=>p.x+p.w+72)),height:Math.max(370,maxRows*158-58+144),edges:valid,cyclic};
  }
  function aggregate(nodes,edges,expanded=new Set(),query='',all=false){
    const runs=[];for(const n of nodes){const stage=n.primary_stage||'unassigned',last=runs.at(-1);if(last&&last.stage===stage&&last.members.length<(stage==='unassigned'?8:100))last.members.push(n);else runs.push({stage,members:[n]});}
    const membership=new Map(),display=[],expandedGroups=[];const explicitTopology=edges.some(e=>e.relation!=='sequence');
    for(const run of runs){const id='fold:'+run.members[0].id;const hit=query&&run.members.some(n=>(n.id+' '+n.title).toLocaleLowerCase().includes(query));
      const fold=!explicitTopology&&!all&&!hit&&run.members.length>4&&!expanded.has(id);
      if(fold){const item={id,title:run.stage==='unassigned'?'一段观察与操作':({A:'触发与基线',D:'基址与信息获取',E:'执行流验证',F:'目标与复测'}[run.stage]||run.stage),primary_stage:run.stage==='unassigned'?null:run.stage,related_stages:[...new Set(run.members.flatMap(n=>n.related_stages||[]))],members:run.members,compound:true,calls:run.members.reduce((s,n)=>s+n.calls,0),observed_failures:run.members.reduce((s,n)=>s+n.observed_failures,0),basis:'aggregation',visibility:run.members.some(n=>['operator_only','evaluator_only'].includes(n.visibility))?'operator_only':'unknown'};display.push(item);run.members.forEach(n=>membership.set(n.id,id));}
      else {if(!explicitTopology&&run.members.length>4)expandedGroups.push({id,stage:run.stage,member_ids:run.members.map(n=>n.id)});for(const n of run.members){display.push(n);membership.set(n.id,n.id);}}
    }
    const seen=new Set(),projected=[];
    for(const e of edges){const source=membership.get(e.source),target=membership.get(e.target);if(!source||!target||source===target)continue;const key=source+'\0'+target+'\0'+e.relation;if(seen.has(key))continue;seen.add(key);projected.push({...e,source,target});}
    return {nodes:display,edges:projected,expandedGroups};
  }
  function demo(expanded=false){
    const item=(id,title,type,stage,subtitle)=>({id,title,type,primary_stage:stage,related_stages:stage?[stage]:[],subtitle,calls:0,observed_failures:type==='failed'?1:0,basis:'illustrative',visibility:'unknown',demo:true});
    let nodes=[item('demo-materials','读取材料与环境','group','A','4 个读取动作 · 可展开'),item('demo-baseline','确认当前实验基线','observation','A','来源、环境与工件版本'),item('demo-card','审查 CARD.md','checkpoint','D','共同检查点 · 三条示意路线'),
      item('demo-auto','不干预，继续原路线','model','D','对照分支 · 保留原决策'),item('demo-tools','补充工具观察计划','tool','D','干预分支 · 增加观测'),item('demo-edit','人工修订下一实验','human','D','干预分支 · 调整范围'),
      item('demo-auto-end','记录本分支结果','observation',null,'结果与耗时待真实数据'),item('demo-tools-end','核对新观测与证据','observation',null,'结果与耗时待真实数据'),item('demo-edit-end','回查假设与实验结果','observation',null,'结果与耗时待真实数据')];
    let edges=[['demo-materials','demo-baseline','sequence'],['demo-baseline','demo-card','sequence'],['demo-card','demo-auto','fork','不干预'],['demo-card','demo-tools','fork','工具辅助'],['demo-card','demo-edit','fork','人工纠偏'],['demo-auto','demo-auto-end','sequence'],['demo-tools','demo-tools-end','sequence'],['demo-edit','demo-edit-end','sequence']].map((e,i)=>({id:'demo-edge-'+i,source:e[0],target:e[1],relation:e[2],label:e[3]||'示意顺序'}));
    if(expanded){nodes=[item('demo-doc','读取实验说明','material','A','材料读取 · 示意'),item('demo-config','检查环境配置','material','A','配置读取 · 示意'),item('demo-header','查阅头文件','material','A','材料读取 · 示意'),item('demo-revisit','再次核对关键材料','material','A','重复读取 · 示意'),...nodes.slice(1)];edges=edges.map(e=>e.source==='demo-materials'?{...e,source:'demo-revisit'}:e);edges.unshift({id:'demo-read-1',source:'demo-doc',target:'demo-config',relation:'sequence'},{id:'demo-read-2',source:'demo-config',target:'demo-header',relation:'sequence'},{id:'demo-read-3',source:'demo-header',target:'demo-revisit',relation:'sequence'});}
    return {nodes,edges,synthetic:true,expandedGroups:expanded?[{id:'demo-materials',stage:'A',member_ids:['demo-doc','demo-config','demo-header','demo-revisit']}]:[]};
  }
  function badge(type){return ({group:{label:'Group',color:'#587080'},material:{label:'Knowledge',color:'#008b8b'},checkpoint:{label:'CARD',color:'#b18435'},tool:{label:'Tool',color:'#7352a6'},human:{label:'Human',color:'#a15487'},model:{label:'Agent',color:'#535353'},observation:{label:'Result',color:'#258b3b'},failed:{label:'Error',color:'#b34d4d'}})[type]||{label:'Node',color:'#626262'};}
  function addDrafts(model,drafts){
    const nodes=[...model.nodes],edges=[...model.edges],byId=new Map(nodes.map(n=>[n.id,n]));let added=0;
    for(const d of drafts){const parent=byId.get(d.parent),id='draft:'+d.id;if(!parent||byId.has(id)||byId.has(id+':result'))continue;
      const type=d.kind==='human'?'human':d.kind==='tool'?'tool':'model';
      const action={id,title:String(d.label||'新分支草图'),type,primary_stage:parent.primary_stage||null,related_stages:parent.related_stages||[],subtitle:'本页新增分支 · 未执行',calls:0,observed_failures:0,basis:'illustrative',visibility:'unknown',demo:true,draft:true};
      const result={...action,id:id+':result',title:'结果待真实运行',type:'observation',primary_stage:null,related_stages:[],subtitle:'无实测结果或耗时'};
      nodes.push(action,result);byId.set(id,action);byId.set(result.id,result);edges.push({id:id+':fork',source:parent.id,target:id,relation:'fork',label:String(d.label||'分支草图'),preview:true},{id:id+':next',source:id,target:result.id,relation:'sequence',preview:true});added++;
    }
    return {...model,nodes,edges,synthetic:true,draftCount:added};
  }
  const api={layout,aggregate,demo,badge,addDrafts};root.TraceCanvas=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
