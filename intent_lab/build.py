# -*- coding: utf-8 -*-
"""A coarse semantic-review canvas, with explicitly attributed human/assistant annotations."""
import json, math, pathlib, sys
from collections import Counter
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from offline_trace.replay import load_samples
from offline_trace.dataset import wire, write_json

ROOT=pathlib.Path(__file__).resolve().parents[1]
ANNOTATIONS={
 'rain-turn6-dev':('排查考试域鉴权与题目采集',[(1,30,'识别考试域与访问入口','模型开始区分主站与考试域，检查原有访问方式。'),(31,63,'追查考试域令牌签发','模型提到 gen_token，继续寻找考试域会话建立方式。'),(64,102,'核对登录跳转与参数','模型先后报告 start/login 入口与 crypt 参数，同时报告 403。'),(103,173,'排查浏览器真实握手','模型提出在浏览器中观察 SPA 登录流程；此段仍属排障尝试。'),(174,202,'整理采集脚本与结果','模型报告补齐参数后取得题目，随后整理脚本；这里只记录自报，不核销验收。'),(203,203,'提交收尾说明','模型在最终消息中汇总接口和采集结果，需回到工具记录核对。')]),
 'engineering-turn170-dev':('调整实验配置并核查执行链路',[(1,20,'梳理现状与实验边界','模型讨论对照条件，读取实现与参考材料。'),(21,40,'实现配置与预检查','模型开始修改配置逻辑，并报告预检查结果。'),(41,64,'联调启动与配置传递','模型检查实验启动和变量传递，发现实际行为与预期不同。'),(65,96,'排查配置未生效原因','模型继续排查上传、检查误报和配置赋值问题。'),(97,111,'核对修复后的阶段行为','模型报告各阶段行为，再进行核查。'),(112,126,'整理后续实验材料','模型检查材料与可比较范围；不把这部分自述当作执行成功。')])}

def build(output):
 out=pathlib.Path(output);out.mkdir(parents=True,exist_ok=False)
 (out/'.gitignore').write_text('*\n!.gitignore\n',encoding='utf-8')
 samples=[]
 for s in load_samples(ROOT/'work/offline-prototype-step1/dataset')[:2]:
  total=s['expected_steps'];width=math.ceil(total/(18 if total>150 else 12));blocks=[]
  for start in range(1,total+1,width):
   end=min(total,start+width-1);events=[e for e in s['events'] if isinstance(e.get('step'),int) and start<=e['step']<=end]
   blocks.append(dict(id=s['id']+':block'+str(len(blocks)+1),start=start,end=end,
     source_event_ids=[e['id'] for e in events],captions=[e.get('text','') for e in events if e['k']=='model_text'],
     actions=[dict(id=e['id'],tool=e.get('tool'),target=e.get('target',''),args=e.get('args','')) for e in events if e['k']=='tool/call'],
     results=[dict(id=e['id'],text=e.get('output',''),error=e.get('error'),diffs=e.get('diffs',[])) for e in events if e['k']=='tool/result']))
  assigned={i for b in blocks for i in b['source_event_ids']}
  unassigned=[e['id'] for e in s['events'] if e['id'] not in assigned]
  title,entries=ANNOTATIONS[s['id']];nodes=[dict(id='goal',parent=None,title=title,summary='目标主题由当前助手根据已有模型字幕审阅归纳，非已批准规划。',block_ids=[b['id'] for b in blocks])]
  for i,(start,end,label,summary) in enumerate(entries):
   nodes.append(dict(id='topic'+str(i+1),parent='goal',title=label,summary=summary,
     block_ids=[b['id'] for b in blocks if b['start']<=end and b['end']>=start],step_range=[start,end]))
  result=dict(id=s['id'],label=s['label'],steps=total,blocks=blocks,unassigned_event_ids=unassigned,nodes=nodes,
    provenance=dict(kind='assistant_semantic_review',native_llm_executed=False,note='当前助手审阅字幕后的语义归纳；不是规则生成的假设，也不是dsh当前模型的运行结果。'))
  write_json(out/(s['id']+'.json'),result);samples.append(result)
  compact=[]
  for b in blocks:
   chosen=[r for r in b['results'] if r['error'] is True]
   chosen+=b['results'][:1]+b['results'][-1:]
   unique={r['id']:r for r in chosen}
   compact.append(dict(id=b['id'],step_range=[b['start'],b['end']],tools=dict(Counter(a['tool'] for a in b['actions'])),
     targets=list(dict.fromkeys(a['target'] for a in b['actions'] if a['target']))[:8],
     model_captions=[x[:500] for x in b['captions'][:1]+b['captions'][-1:]],
     result_samples=[dict(event_id=r['id'],native_error=r['error'],head=r['text'][:250],tail=r['text'][-250:]) for r in list(unique.values())[:6]],
     result_count=len(b['results']),omission_note='模型输入为抽样，完整返回、Diff和源引用在本地块数据中保留'))
  write_json(out/(s['id']+'.native-input.json'),dict(blocks=compact,approved_boundary='unavailable',source=s['id']))
 payload=wire(dict(samples=samples)).decode().replace('<','\\u003c').replace('&','\\u0026')
 html=(ROOT/'intent_lab/view.html').read_text('utf-8').replace('__DATA__',payload)
 (out/'intent-tree.html').write_text(html,encoding='utf-8')
 print(json.dumps(dict(path=str((out/'intent-tree.html').resolve()),samples=[dict(id=s['id'],blocks=len(s['blocks']),nodes=len(s['nodes']),unassigned=len(s['unassigned_event_ids'])) for s in samples],native_llm_executed=False)))
if __name__=='__main__':build(sys.argv[1])
