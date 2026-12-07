'use strict';
// All log content is assigned to textContent, never interpreted as markup.
const $ = id => document.getElementById(id);
let latest = null, revision = -1, selected = null, selectedGeneration = -1, selectedEnvelope = null;
let actionBusy = false, detailTicket = 0, sliderBusy = false;
const base = new URL('./', location.href);

async function api(name, action) {
  const response = await fetch(new URL(name, base), action ? {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(action)
  } : {cache:'no-store'});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}
function error(message) { $('error').hidden = !message; $('error').textContent = message || ''; }
function date(ms) {
  if (ms === null) return '时间未记录';
  const d = new Date(ms);
  return Number.isNaN(d.valueOf()) ? String(ms) : d.toLocaleTimeString([], {hour12:false}) + '.' + String(d.getMilliseconds()).padStart(3,'0');
}
function stat(label, value) {
  const div = document.createElement('div'); div.className='stat'; div.textContent=label;
  const b=document.createElement('b'); b.textContent=String(value); div.append(b); return div;
}
async function choose(seq, generation) {
  selected=seq; selectedGeneration=generation;
  const ticket=++detailTicket;
  selectedEnvelope=null; $('download').disabled=true;
  $('raw').textContent='正在读取此刻可见的事件原文…';
  if (seq < latest.first_seq) {
    $('raw').textContent='尚未派发事件。'; $('eventTitle').textContent='事件原文'; return;
  }
  try {
    const data=await api(`event?seq=${encodeURIComponent(seq)}&generation=${generation}`);
    if (ticket!==detailTicket || !latest || data.generation!==latest.generation || seq>latest.cursor) return;
    selectedEnvelope=data.envelope;
    $('eventTitle').textContent=`seq ${seq} · ${data.envelope.payload.type || 'unknown'}`;
    $('raw').textContent=JSON.stringify(data.envelope,null,2); $('download').disabled=false;
  } catch (e) { if(ticket===detailTicket) error(e.message); }
}
function render(data) {
  if (data.revision < revision) return;
  const changed=!latest || data.cursor!==latest.cursor || data.generation!==latest.generation;
  const previousGeneration=latest ? latest.generation : -1;
  latest=data; revision=data.revision;
  $('connection').textContent=data.playing?'正在回放':'已暂停';
  $('position').textContent=`seq ${data.cursor} / ${data.last_seq} · 共 ${data.total} 条`;
  $('generation').textContent=`回放 epoch ${data.generation}`;
  if(!sliderBusy) { $('scrub').min=data.first_seq-1; $('scrub').max=data.last_seq; $('scrub').value=data.cursor; }
  $('seekSeq').min=data.first_seq-1; $('seekSeq').max=data.last_seq;
  $('speed').value=String(data.speed); $('mode').value=data.mode;
  $('play').disabled=data.playing||data.terminal; $('pause').disabled=!data.playing;
  $('next').disabled=data.terminal; $('step').disabled=data.terminal;
  $('seekTimeButton').disabled=!data.time_seek_available;
  $('banner').textContent=data.failure?`回放已停止：${data.failure}`:
    data.terminal?`已到可验证前缀末尾。${data.source_gaps.length?'源数据有缺口或截断；没有跨过缺口补播。':'没有重新执行任何工具。'}`:
    data.prior_state_unknown?'这是切片日志：切片之前的状态未知；不会伪造完整历史。':
    data.mode==='compressed'?'当前压缩长等待，不是原始 1x 节奏。跳转不会自动调用下游模型。':'按原始事件间隔回放；毫秒时间戳不代表逐字流式输出时刻。';
  if (!changed) return;
  $('state').textContent=JSON.stringify(data.state,null,2);
  const calls=Object.values(data.state.calls),jobs=Object.values(data.state.jobs);
  $('counts').replaceChildren(stat('在途工具',calls.filter(x=>x.state==='pending').length),
    stat('已返回工具',calls.filter(x=>x.state==='returned').length),stat('后台运行',jobs.filter(x=>x.state==='pending').length),
    stat('投影缺口',data.state.projection_gaps.length));
  const fragment=document.createDocumentFragment();
  for(const row of data.events){
    const b=document.createElement('button'); b.className='event'+(row.seq===selected?' selected':'');
    const title=document.createElement('strong'); title.textContent=`${row.seq} · ${row.kind}`;
    const meta=document.createElement('span'); meta.textContent=`${date(row.time_ms)} · ${row.length} bytes`;
    b.append(title,meta); b.onclick=()=>{$('follow').checked=false; choose(row.seq,data.generation);}; fragment.append(b);
  }
  $('events').replaceChildren(fragment);
  if($('follow').checked || selected===null || selected>data.cursor || previousGeneration!==data.generation) choose(data.cursor,data.generation);
}
async function action(command, fields={}) {
  if(actionBusy) return;
  actionBusy=true; error('');
  try { render(await api('action',{command,...fields})); }
  catch(e){ error(e.message); }
  finally{actionBusy=false;}
}
$('play').onclick=()=>action('play'); $('pause').onclick=()=>action('pause');
$('next').onclick=()=>action('next'); $('step').onclick=()=>action('step');
$('seek').onclick=()=>action('seek',{seq:Number($('seekSeq').value)});
$('seekTimeButton').onclick=()=>action('seek_time',{time_ms:Number($('seekTime').value)});
$('speed').onchange=()=>action('speed',{speed:Number($('speed').value)});
$('mode').onchange=()=>action('mode',{mode:$('mode').value});
$('scrub').oninput=()=>{sliderBusy=true;$('position').textContent=`定位到 seq ${$('scrub').value}`;};
$('scrub').onchange=async()=>{await action('seek',{seq:Number($('scrub').value)});sliderBusy=false;};
$('follow').onchange=()=>{if($('follow').checked&&latest)choose(latest.cursor,latest.generation);};
$('download').onclick=()=>{
  if(!selectedEnvelope)return;
  const url=URL.createObjectURL(new Blob([JSON.stringify(selectedEnvelope,null,2)],{type:'application/json'}));
  const a=document.createElement('a');a.href=url;a.download=`event-${selectedEnvelope.native_seq}.json`;a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
};
async function refresh(){
  try{if(!actionBusy)render(await api('status'));}
  catch(e){$('connection').textContent='连接中断';error(e.message);}
  finally{setTimeout(refresh,500);}
}
refresh();
