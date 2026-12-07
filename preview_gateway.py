"""Serve the additive preview on 8777, forwarding UI API calls to the dsh backend."""
from __future__ import annotations

import argparse
import json
from dsh_catalog import catalog
from trace_ui import TraceUIService
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

STATIC = Path(__file__).resolve().parent / 'static'


def handler(upstream, trace_state_dir=None):
    traces=TraceUIService(upstream,trace_state_dir)
    class Gateway(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)

        def end_headers(self):
            self.send_header('Cache-Control', 'no-store')
            super().end_headers()

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path.startswith('/api/trace-ui/'):
                self.trace_route('GET');return
            if path in ('/', '/index.html'):
                self.send_response(302)
                self.send_header('Location', '/static/next/index.html')
                self.send_header('Content-Length', '0')
                self.end_headers()
            elif path == '/api/dsh/catalog':
                headers = {key: self.headers[key] for key in ('Authorization', 'X-HLB-Token') if key in self.headers}
                try:
                    with urllib.request.urlopen(urllib.request.Request(upstream + '/api/sessions', headers=headers), timeout=10) as response:
                        response.read()
                    self.json_response(catalog())
                except urllib.error.HTTPError as exc:
                    self.json_response({'error': 'Backend authentication required'}, exc.code)
                except OSError as exc:
                    self.json_response({'error': str(exc)}, 502)
            elif path.startswith('/api/'):
                self.proxy()
            elif path.startswith('/static/'):
                self.path = self.path[len('/static'):]
                super().do_GET()
            else:
                self.send_error(404)

        def json_response(self, data, status=200):
            raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            if urllib.parse.urlsplit(self.path).path.startswith('/api/trace-ui/'):
                self.trace_route('POST');return
            if urllib.parse.urlsplit(self.path).path == '/api/dsh/attach':
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if size < 0 or size > 16384:
                        raise ValueError('invalid request length')
                    body = json.loads(self.rfile.read(size))
                    item = next((x for x in catalog()['sessions'] if x['id'] == body.get('external_session_id')), None)
                    if not item:
                        raise ValueError('session not found in current user catalog')
                    mode = body.get('mode', 'card')
                    if mode not in ('card', 'off', 'auto_step'):
                        raise ValueError('invalid breakpoint mode')
                    headers = {'Content-Type': 'application/json'}
                    for key in ('Authorization', 'X-HLB-Token'):
                        if key in self.headers: headers[key] = self.headers[key]
                    def request(path, data=None):
                        r = urllib.request.Request(upstream + path, headers=headers, data=None if data is None else json.dumps(data).encode('utf-8'))
                        with urllib.request.urlopen(r, timeout=60) as response: return json.load(response)
                    hosts = request('/api/hosts')['hosts']
                    reused = any(h['external_session_id']==item['id'] and h['namespace']=='desktop' for h in hosts)
                    host = request('/api/hosts', {'external_session_id':item['id'],'namespace':'desktop','workspace_dir':item.get('workspace_dir'),'title':item['title']})['host']
                    self.json_response({'host':host,'reused':reused,'catalog_session':item,'instruction':'宿主已收录，尚未创建任务。需要观测时新建任务；接入确认后正常发送需求即可。'})
                except (ValueError, KeyError, StopIteration) as exc:
                    self.json_response({'error': str(exc)}, 400)
                except (OSError, urllib.error.URLError) as exc:
                    self.json_response({'error': str(exc)}, 502)
                return
            if urllib.parse.urlsplit(self.path).path.startswith('/api/'):
                self.proxy()
            else:
                self.send_error(404)

        def do_DELETE(self):
            if urllib.parse.urlsplit(self.path).path.startswith('/api/'):
                self.proxy()
            else:
                self.send_error(404)

        def trace_route(self, method):
            try:
                headers={k:self.headers[k] for k in ('Authorization','X-HLB-Token') if k in self.headers}
                parts=urllib.parse.urlsplit(self.path).path.strip('/').split('/')[2:]
                # New read/analysis routes honor the same backend authentication as other APIs.
                traces.read('/api/sessions',headers)
                body={}
                if method=='POST':
                    size=int(self.headers.get('Content-Length','0'))
                    if not 0<size<=20000:raise ValueError('invalid analysis request length')
                    body=json.loads(self.rfile.read(size))
                    if not isinstance(body,dict):raise ValueError('request body must be an object')
                if parts==['config']:
                    self.json_response(traces.config(body if method=='POST' else None));return
                if len(parts)>=2:
                    sid=traces.sid(parts[0]);action=parts[1]
                    if method=='GET' and action=='snapshot':self.json_response(traces.snapshot(sid,headers));return
                    if method=='GET' and action=='history':self.json_response(traces.history(sid));return
                    if method=='GET' and action=='family':self.json_response(traces.family(sid,headers));return
                    if method=='POST' and action=='organize':self.json_response(traces.start(sid,body,headers),202);return
                    if method=='POST' and action=='cancel':self.json_response(traces.cancel(sid,str(body.get('job_id',''))));return
                    if method=='GET' and action=='family.zip':
                        raw=traces.family_zip(sid,headers);self.send_response(200);self.send_header('Content-Type','application/zip');self.send_header('Content-Disposition','attachment; filename="humanloop-family-'+sid+'.zip"');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
                self.json_response({'error':'trace UI route not found'},404)
            except urllib.error.HTTPError as exc:self.json_response({'error':'Backend HTTP '+str(exc.code)},exc.code)
            except (ValueError,KeyError) as exc:self.json_response({'error':str(exc)},400)
            except (OSError,urllib.error.URLError) as exc:self.json_response({'error':type(exc).__name__+': trace backend unavailable'},502)

        def proxy(self):
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if size < 0 or size > 16 * 1024 * 1024:
                    self.send_error(413)
                    return
                body = self.rfile.read(size) if self.command == 'POST' else None
                headers = {key: self.headers[key] for key in
                           ('Content-Type', 'X-HLB-Token', 'Authorization') if key in self.headers}
                request = urllib.request.Request(upstream + self.path, data=body,
                                                 headers=headers, method=self.command)
                try:
                    response = urllib.request.urlopen(request, timeout=60)
                except urllib.error.HTTPError as exc:
                    response = exc
                with response:
                    raw = response.read()
                    self.send_response(response.code)
                    self.send_header('Content-Type', response.headers.get('Content-Type', 'application/json'))
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
            except (OSError, ValueError) as exc:
                self.send_error(502, 'dsh backend unavailable: ' + str(exc))

    return Gateway


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8777)
    parser.add_argument('--upstream-port', type=int, default=8766)
    args = parser.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1', args.port), handler('http://127.0.0.1:' + str(args.upstream_port)))
    print('Preview gateway on http://127.0.0.1:%d -> dsh API :%d' % (args.port, args.upstream_port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
