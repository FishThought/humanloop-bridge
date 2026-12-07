import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from server import BridgeServer
from trace_ui import project,validate_result,TraceUIService

class TraceDetailTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.server=BridgeServer(port=0,data_dir=Path(self.tmp.name)/'runtime',auth_enabled=False);self.server.start_background()
        self.store=self.server.app.store;self.sid=self.store.create_session(title='fixture')['session_id']
        self.store.handle_pre_tool(session_id=self.sid,tool_name='read',tool_input={'path':'README.md'})
        self.store.handle_post_tool(session_id=self.sid,tool_name='read',tool_response={'content':[{'type':'text','text':'recorded fixture'}]})
        self.models=[]
    def tearDown(self):
        for m in self.models:m.shutdown();m.server_close()
        self.server.close();self.tmp.cleanup()
    def api(self,path,body=None):
        req=urllib.request.Request(self.server.base_url+'/api/trace-ui/'+path,data=None if body is None else json.dumps(body).encode(),headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=8)as r:return json.load(r)
    def model(self,wrong=False):
        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));wire=json.loads(body['messages'][-1]['content']);ref='invented' if wrong else wire['events'][0]['event_id']
                value={'stage_summary':{'overview':'fixture only','progress':'','problems':'','missing':''},'semantic_steps':[{'source_event_ids':[ref],'title':'fixture','category':'inspect','verdict':'正常探索','comment':'mock response','badge':''}]}
                raw=json.dumps({'choices':[{'message':{'content':json.dumps(value)}}],'usage':{'fixture':True}}).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
            def log_message(self,*args):pass
        m=ThreadingHTTPServer(('127.0.0.1',0),Model);threading.Thread(target=m.serve_forever,daemon=True).start();self.models.append(m);return 'http://127.0.0.1:'+str(m.server_address[1])
    def wait(self):
        for i in range(100):
            h=self.api(self.sid+'/history')
            if h['jobs'] and h['jobs'][-1]['status'] not in ('preparing','running'):return h
            time.sleep(.02)
        self.fail('analysis did not settle')
    def test_snapshot_projection_and_family_zip(self):
        child=self.store.create_session(title='child-fixture',parent_session_id=self.sid,parent_checkpoint_id='C01')['session_id']
        family=self.api(self.sid+'/family');self.assertEqual(len(family['nodes']),2)
        x=self.api(self.sid+'/snapshot');self.assertGreaterEqual(len(x['events']),2);self.assertEqual(len(x['projection']['raw']),len(x['events']))
        with urllib.request.urlopen(self.server.base_url+'/api/trace-ui/'+self.sid+'/family.zip')as r:raw=r.read();self.assertEqual(r.headers['Content-Type'],'application/zip')
        with zipfile.ZipFile(io.BytesIO(raw))as z:self.assertIsNone(z.testzip());self.assertIn('manifest.json',z.namelist());self.assertIn('summary.csv',z.namelist())
    def test_semantic_job_real_http_mock_and_idempotence(self):
        url=self.model();c=self.api('config',{'url':url,'model':'fixture','api_key':'secret-fixture','protocol':'openai'});self.assertTrue(c['has_api_key']);self.assertNotIn('api_key',c)
        body={'request_id':'same-request'};j=self.api(self.sid+'/organize',body);again=self.api(self.sid+'/organize',body);self.assertEqual(j['id'],again['id'])
        h=self.wait();self.assertEqual(h['jobs'][-1]['status'],'succeeded');self.assertEqual(len(h['reviews']),1);self.assertEqual(h['reviews'][0]['viewpoint'],'model_opinion')
        self.assertNotIn('secret-fixture',json.dumps(h))
    def test_model_cannot_invent_evidence(self):
        self.api('config',{'url':self.model(True),'model':'fixture','protocol':'openai'});self.api(self.sid+'/organize',{'request_id':'wrong-refs'})
        h=self.wait();self.assertEqual(h['jobs'][-1]['status'],'failed');self.assertEqual(h['reviews'],[])
    def test_timeout_not_execution_failure_and_static_folding(self):
        ev={'event_id':'e1','seq':1,'type':'hook_post','payload':{'tool_name':'hl_wait_decision','failed':True,'excerpt':'Request timed out'}}
        ev2=dict(ev,event_id='e2',seq=2);p=project([ev,ev2]);self.assertEqual(p['raw'][0]['status'],'timeout');self.assertEqual(p['static'][0]['count'],2)
        self.assertEqual(p['static'][0]['source_event_ids'],['e1','e2']);self.assertEqual(len(p['raw']),2)
    def test_range_rejects_and_no_config_no_call(self):
        with self.assertRaises(urllib.error.HTTPError):self.api(self.sid+'/organize',{'request_id':'no-config'})
        self.assertEqual(self.api(self.sid+'/history')['jobs'],[])
    def test_cancellation_and_interrupted_job(self):
        rt=TraceUIService(self.server.base_url,Path(self.tmp.name)/'analysis')
        rt.running.add('job');rt.save(rt.root/self.sid/'analyses.json',{'jobs':[{'id':'job','status':'running'}],'reviews':[]})
        self.assertEqual(rt.cancel(self.sid,'job')['status'],'cancelled');rt.running.clear();self.assertEqual(rt.history(self.sid)['jobs'][0]['status'],'cancelled')
        rt.save(rt.root/self.sid/'analyses.json',{'jobs':[{'id':'other','status':'running'}],'reviews':[]});self.assertEqual(rt.history(self.sid)['jobs'][0]['status'],'interrupted')
    def test_native_routes_obey_auth(self):
        auth=BridgeServer(port=0,data_dir=Path(self.tmp.name)/'auth',auth_enabled=True);auth.start_background()
        try:
            with self.assertRaises(urllib.error.HTTPError)as e:urllib.request.urlopen(auth.base_url+'/api/trace-ui/config')
            self.assertEqual(e.exception.code,401)
        finally:auth.close()

    def test_concurrent_native404_falls_back_for_both_requests(self):
        if not shutil.which('node'):self.skipTest('node unavailable')
        script=r'''import fs from 'node:fs';
const text=fs.readFileSync('static/next/session-trace.js','utf8');
const a=text.indexOf(" let serviceBase='';"),b=text.indexOf(' const request=',a);let calls=[];
const fake=async(url)=>{calls.push(url);await Promise.resolve();return {status:url.startsWith('http:')?200:404,ok:url.startsWith('http:'),json:async()=>({url})}};
const invoke=new Function('fetch','localStorage',text.slice(a,b)+"return Promise.all([traceAPI('/api/trace-ui/a/snapshot'),traceAPI('/api/trace-ui/a/history')]);");
const results=await invoke(fake,{getItem(){return ''}});
if(results.some(r=>!r.url.startsWith('http://127.0.0.1:8779/'))||calls.length!==4)throw Error(JSON.stringify(calls));
console.log('CONCURRENT_TRACE_FALLBACK_PASS');'''
        r=subprocess.run(['node','--input-type=module','-e',script],cwd=str(Path(__file__).resolve().parent.parent),capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)
