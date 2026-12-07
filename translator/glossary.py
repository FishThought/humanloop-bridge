"""Neutral local annotations, never replacement text or inferred explanations."""
import hashlib
import json
from pathlib import Path

RAW=Path(__file__).with_name('glossary-v1.json').read_bytes()
DATA=json.loads(RAW.decode('utf-8'))
REVISION=DATA['version']+'-'+hashlib.sha256(RAW).hexdigest()[:16]


def glossary():return dict(glossary_revision=REVISION,entries=json.loads(RAW.decode('utf-8'))['entries'])


def evidence_guide(record):
    raw=record.get('payload',record) if isinstance(record,dict) else {}
    raw=raw if isinstance(raw,dict) else {}
    kind=raw.get('type');data=raw.get('data',{});data=data if isinstance(data,dict) else {}
    if kind=='tool/call':text='记录了一次工具请求；请求不证明已执行或已完成。'
    elif kind in ('model_reasoning','model_text'):text='这是模型的表达或自述，不是独立执行或验收凭证。'
    elif kind=='tool/result':
        result=data.get('message',data);result=result if isinstance(result,dict) else {}
        codes=[result[k] for k in ('exit_code','exitCode') if k in result]
        from distiller.signals import HTTP,text_of
        match=HTTP.search(text_of(result.get('content',result.get('output',''))))
        if match:
            text='工具返回文本中记录了HTTP '+match[1]+'；状态码本身不证明具体原因或任务已经达标。'
        elif codes and all(type(c) is int and c==codes[0] for c in codes):
            text='工具返回退出码 '+str(codes[0])+'；仅表示报告的执行状态，不等于验收通过。'
        elif result.get('isError'):text='工具返回了错误标记；具体影响需结合这条记录和目标核对。'
        else:text='记录了工具返回；退出状态或验收范围未被这条记录单独证明。'
    elif kind in ('file/edit','file/write'):text='记录了文件变更；内容改变不代表测试已覆盖该版本。'
    else:text='原始记录，需结合上下文阅读；本导读不推断未记录的原因。'
    return dict(rules_revision='evidence-guide/v1',text=text,authority='deterministic_event_type_not_acceptance')
