"""Loopback observer UI. Controls translate/commit only, not the source Agent."""
import copy
import hashlib
import base64
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlparse
from distiller.signals import wire
from .packet import frontier

from pathlib import Path
from .view import CSS,shared_script
from .reader import ReaderAPI,ASSETS,page as reader_page
from .snapshots import SnapshotStore,SnapshotError
from build_identity import loaded_identity

# Freeze assets with their actual byte fingerprint when this module is loaded,
# not when a later HTTP request rereads an edited working tree.
READER_ASSETS={name:path.read_bytes() for name,path in ASSETS.items()}
_READER_TEMPLATE=Path(__file__).with_name('reader.html').read_bytes()
READER_BUILD=loaded_identity()
_reader_hash=hashlib.sha256()
for _name in sorted(('translator/reader_app.js','translator/reader.html','translator/reader.css','translator/reader_step4.js','translator/reader_explainer.js','translator/reader_study.js')):
    _asset={'translator/reader_app.js':'reader.js','translator/reader.html':None,'translator/reader.css':'reader.css','translator/reader_step4.js':'step4.js','translator/reader_explainer.js':'explanation.js','translator/reader_study.js':'study.js'}[_name]
    _bytes=_READER_TEMPLATE if _asset is None else READER_ASSETS[_asset]
    _reader_hash.update(_name.encode('utf-8')+b'\0'+hashlib.sha256(_bytes).digest())
READER_BUILD['fingerprints']['reader']=_reader_hash.hexdigest()
READER_HTML=_READER_TEMPLATE.decode('utf-8').replace('__READER_BUILD__',READER_BUILD['fingerprints']['reader'])

PAGE='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Humanloop 观察者</title><style>__STYLE__</style><h1>意图树观察者</h1><p>只暂停翻译与画面提交，不暂停后台工作 Agent；边界标记仅供确认，不是工具门禁。</p><button data-action="pause">⏸ 等在飞落地后暂停</button><button data-action="cancel">⏹ 立即定格</button><button data-action="step">⏭ 推进一批</button><button data-action="resume">▶ 追赶已可见前缀</button><input id="seq" type="number"><button data-action="seek">⏪ 回退对照</button><select id="sensitivity"><option>quiet_guard</option><option>proactive_patrol</option></select><p id="status"></p><p id="caption"></p><main><section><section id="tree"></section><section id="transitions"></section></section><section><pre id="notice"></pre><details id="archive"><summary>展开本地归档（不调用模型）</summary><pre id="archiveText"></pre></details><pre id="evidence"></pre></section></main><script>__SCRIPT__</script></html>'.replace('__STYLE__',CSS)
SCRIPT=shared_script()+'\n'+Path(__file__).with_name('observer_app.js').read_text(encoding='utf-8')


class Observer:
    def __init__(self,run,output=None):
        self.run=run;self.output=output;self.token=secrets.token_urlsafe(32);self.stop=threading.Event();self.error=None;self.sensitivity='quiet_guard'
        if run.snapshot_store is None:
            if output is not None:
                folder=Path(output);folder.mkdir(parents=True,exist_ok=True)
                if not (folder/'.gitignore').exists():(folder/'.gitignore').write_text('*\n',encoding='utf-8')
            run.enable_snapshots(SnapshotStore(Path(output)/'snapshots.sqlite3' if output is not None else None))
        self.build=copy.deepcopy(READER_BUILD);run.reader_build=self.build
        self.reader_assets=dict(READER_ASSETS)
        self.reader_html=READER_HTML
        self.reader=ReaderAPI(run)
        owner=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def send(self,status,data,html=False):
                raw=data.encode('utf-8') if html else wire(data).encode('utf-8')
                self.send_response(status);self.send_header('Content-Type','text/html; charset=utf-8' if html else 'application/json');self.send_header('Content-Length',str(len(raw)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
                self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self' 'sha256-"+base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()+"'; style-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                self.end_headers();self.wfile.write(raw)
            def asset(self,name):
                path=ASSETS.get(name)
                if path is None:return self.send(404,dict(error='asset_not_found'))
                raw=owner.reader_assets[name];self.send_response(200)
                self.send_header('Content-Type','text/css; charset=utf-8' if name.endswith('.css') else 'text/javascript; charset=utf-8')
                self.send_header('Content-Length',str(len(raw)));self.send_header('X-Content-Type-Options','nosniff');self.send_header('Cache-Control','no-store')
                self.end_headers();self.wfile.write(raw)
            def admit(self):
                expected='127.0.0.1:'+str(owner.server.server_port)
                if self.headers.get('Host')!=expected:return False
                origin=self.headers.get('Origin')
                if origin and origin!='http://'+expected:return False
                return secrets.compare_digest(self.headers.get('Authorization',''),'Bearer '+owner.token)
            def do_GET(self):
                local=self.headers.get('Host')=='127.0.0.1:'+str(owner.server.server_port)
                if self.path=='/' and local:return self.send(200,owner.reader_html,True)
                if self.path=='/debug' and local:return self.send(200,PAGE.replace('__SCRIPT__',SCRIPT),True)
                if self.path.startswith('/reader-assets/') and local:return self.asset(self.path[len('/reader-assets/'):])
                if not self.admit():return self.send(403,dict(error='forbidden'))
                if self.path.startswith('/api/reader/'):
                    try:return self.send(200,owner.reader.get(self.path))
                    except SnapshotError as e:
                        code=str(e)
                        status=409 if code in ('snapshot_scope_changed','snapshot_not_in_observed_prefix','evidence_not_in_displayed_snapshot') else 404 if 'not_found' in code or code in ('evidence_not_referenced_by_snapshot','focus_not_in_snapshot') else 507
                        return self.send(status,dict(error=code))
                    except (ValueError,KeyError,TypeError):return self.send(400,dict(error='invalid_reader_query'))
                    except Exception as e:
                        owner.run.reader_warnings=(owner.run.reader_warnings+['reader_get:'+type(e).__name__])[-10:]
                        return self.send(503,dict(error='reader_view_temporarily_unavailable'))
                if self.path=='/api/archive':
                    with owner.run.scheduler.lock:return self.send(200,dict(nodes=owner.run.scheduler.tree['nodes']))
                if self.path.startswith('/api/evidence?'):
                    from urllib.parse import parse_qs
                    import re
                    q=parse_qs(urlparse(self.path).query);ref=q.get('ref',[''])[0];m=re.fullmatch(r'E(\d+):\d+',ref)
                    if not m:return self.send(400,dict(error='invalid_ref'))
                    seq=int(m[1]);s=owner.run.scheduler
                    if not owner.run.source.first<=seq<=s.semantic_committed_seq:return self.send(409,dict(error='evidence_not_in_committed_prefix'))
                    return self.send(200,owner.run.source.rows[seq-owner.run.source.first])
                if self.path!='/api/state':return self.send(404,dict(error='not_found'))
                s=owner.run.scheduler
                with s.lock:
                    visible=[r for r in owner.run.records if r.get('status')=='committed' and r.get('replay_generation',0)==s.replay_generation and r['packet']['identity']['through_seq']<=s.semantic_committed_seq]
                    latest=visible[-1] if visible else {}
                    display=latest.get('display_previews',{}).get(owner.sensitivity,latest.get('display',{}))
                    notice=latest.get('proposal',{}).get('alignment_check') if display.get('visible') else None
                    self.send(200,dict(state=s.state,raw_seen_seq=s.raw_seen_seq,static_visible_seq=s.static_visible_seq,semantic_committed_seq=s.semantic_committed_seq,pending_events=s.pending_events,tree=frontier(s.tree),notice=notice,error=owner.error,alignment_check=latest.get('proposal',{}).get('alignment_check'),
                                       replay_generation=s.replay_generation,sensitivity=owner.sensitivity,batch_diff=latest.get('batch_diff',[]),boundary_markers=latest.get('boundary_markers',[])))
            def do_POST(self):
                if not self.admit():return self.send(403,dict(error='forbidden'))
                if self.path.startswith('/api/reader/'):
                    try:
                        size=int(self.headers.get('Content-Length','0'))
                        if not 0<size<=16000:raise ValueError('body_limit')
                        from dsh_replay.store import strict_json
                        body=strict_json(self.rfile.read(size));return self.send(200,owner.reader.post(self.path,body))
                    except SnapshotError as e:return self.send(409,dict(error=str(e)))
                    except (ValueError,KeyError,TypeError):return self.send(400,dict(error='invalid_reader_action'))
                    except Exception as e:
                        owner.run.reader_warnings=(owner.run.reader_warnings+['reader_post:'+type(e).__name__])[-10:]
                        return self.send(503,dict(error='reader_action_temporarily_unavailable'))
                if self.path!='/api/action':return self.send(404,dict(error='not_found'))
                if owner.run.read_only:return self.send(409,dict(error='recorded_reader_has_no_translation_controls'))
                try:
                    size=int(self.headers.get('Content-Length','0'))
                    if not 0<size<=1024:raise ValueError('body_limit')
                    body=json.loads(self.rfile.read(size));s=owner.run.scheduler;action=body['action']
                    if action=='pause':s.pause()
                    elif action=='cancel':owner.run.cancel()
                    elif action=='resume':s.resume()
                    elif action=='step':s.step()
                    elif action=='seek':
                        if not owner.run.source.first-1<=body['seq']<=owner.run.last:raise ValueError('seek_out_of_source')
                        owner.run.cancel();s.seek(body['seq'],preserve_observed=True);owner.run.sentinel=type(owner.run.sentinel)();owner.error=None
                        owner.run.preview_sentinels={mode:type(owner.run.sentinel)() for mode in ('quiet_guard','proactive_patrol')}
                    elif action=='sensitivity':
                        if body['value'] not in ('quiet_guard','proactive_patrol'):raise ValueError('sensitivity_invalid')
                        owner.sensitivity=body['value'];owner.run.sensitivity=body['value']
                    else:raise ValueError('unknown_action')
                    self.send(200,dict(ok=True))
                except (ValueError,KeyError,TypeError):self.send(400,dict(error='invalid_observer_action'))
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.url='http://127.0.0.1:'+str(self.server.server_port)+'/#'+self.token

    def worker(self):
        while not self.stop.wait(.05):
            try:
                if not self.run.read_only and self.run.scheduler.state in ('running','stepping_one') and self.run.scheduler.pending_events:
                    self.run.tick()
                    if self.output is not None:
                        from pathlib import Path
                        Path(self.output,'trace.jsonl').write_text(''.join(wire(r)+'\n' for r in self.run.records),encoding='utf-8')
            except Exception as e:
                self.error=type(e).__name__;self.run.reader_error=self.error;self.run.scheduler.pause(True)

    def serve(self):
        thread=threading.Thread(target=self.worker,daemon=True);thread.start()
        try:self.server.serve_forever()
        finally:self.stop.set();self.run.cancel();self.server.server_close();thread.join(timeout=2)
