"""Shareable, redacted, CSP-constrained four-arm snapshot review."""
import base64
import hashlib
from pathlib import Path
from distiller.signals import wire
from distiller.privacy import discover,redact_export
from .packet import frontier
from .view import CSS,shared_script


def write_review(path,records,redactor):
    public=[];last_trees={}
    for r in records:
        arm=r.get('arm','observer')
        if r.get('tree'):last_trees[arm]=r['tree']
        tree=last_trees.get(arm)
        p=r.get('proposal',{})
        public.append(dict(arm=arm,cut=r['packet']['identity']['through_seq'],tree=frontier(tree) if tree else None,
                           now_caption=p.get('now_caption',tree.get('now_caption','') if tree else ''),
                           alignment=p.get('alignment_check'),ask=p.get('ask_suggestion'),
                           display=r.get('display'),display_previews=r.get('display_previews',{}),status=r.get('status'),
                           batch_diff=r.get('batch_diff',[]),boundary_markers=r.get('boundary_markers',[]),
                           facts=r['packet'].get('delta_blocks',[])))
    discover(redactor,public);public=redact_export(redactor,public)
    payload=base64.b64encode(wire(public).encode('utf-8')).decode('ascii')
    script=shared_script()+'\n'+Path(__file__).with_name('review_app.js').read_text(encoding='utf-8')
    sh=base64.b64encode(hashlib.sha256(script.encode('utf-8')).digest()).decode('ascii')
    page='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-__HASH__'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>Humanloop · 四臂翻译审阅</title><style>__STYLE__</style><h1>意图树 · 四臂录制结果审阅</h1><p>只回放已录制结果；暂停/灵敏度预览不调用模型，不暂停工作 Agent。边界均为建议标记，不是工具门禁。</p><label>实验臂 <select id="arm"></select></label><label>提示灵敏度 <select id="sensitivity"><option>quiet_guard</option><option>proactive_patrol</option></select></label><button id="play">播放快照</button><button id="pause">暂停画面</button><button id="next">下一快照</button><button id="back">回退对照</button><input id="cut" type="range" min="0" value="0"><p id="position"></p><p id="caption"></p><main><section><section id="tree"></section><p id="empty">没有生成模拟树：没有提交的结果会明确留空。</p><h3>转向原因</h3><section id="transitions"></section></section><section><h3>只读对齐提示</h3><pre id="alignment"></pre><h3>本批压缩事实</h3><pre id="facts"></pre></section></main><p>人工验收：①已验证推进是什么？②受阻并如何换路？③尚未解决什么？④当前最后状态？本页不自动打语义分。</p><script id="data" type="application/octet-stream">__PAYLOAD__</script><script>__SCRIPT__</script></html>'''
    page=page.replace('__HASH__',sh).replace('__STYLE__',CSS).replace('__PAYLOAD__',payload).replace('__SCRIPT__',script)
    Path(path).write_text(page,encoding='utf-8')
