import copy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from offline_trace.dataset import build_dataset, wire, file_hash
from offline_trace.fixtures import write_fixtures
from offline_trace.replay import load_samples
from offline_trace.batching import batches_for, templates, reason_extract, COMMON_LIMIT, REASON_LIMIT, INPUT_LIMIT, SKELETON_LIMIT
from offline_trace.tree_state import TreeState, PatchError
from offline_trace.fixture_provider import response
from offline_trace.render import build_report

ROOT = Path(__file__).resolve().parents[1]


def node_json(script, value):
    p = subprocess.run([shutil.which("node"), "-e", script, str(ROOT / "offline_trace/core.js")], input=wire(value), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode:
        raise AssertionError(p.stderr.decode("utf-8", "replace"))
    return json.loads(p.stdout)


PREFIX = "const fs=require('fs'),vm=require('vm');vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));const x=JSON.parse(fs.readFileSync(0,'utf8'));"


class PatchTests(unittest.TestCase):
    def setUp(self):
        self.state=TreeState("fixture")
        self.patch=response()

    def apply(self,p=None,visible=None,editable=None):
        return self.state.apply(p or self.patch,"b1","request1",visible or ["fixture:E1"],editable or ["fixture:E1"])

    def rejected(self,p,reason=None):
        before=wire(self.state.nodes);version=self.state.version
        with self.assertRaises(PatchError) as ctx:self.apply(p)
        self.assertEqual(before,wire(self.state.nodes));self.assertEqual(version,self.state.version)
        if reason:self.assertEqual(str(ctx.exception),reason)

    def test_valid_and_idempotent(self):
        self.assertEqual(self.apply()["version"],1);self.assertTrue(self.apply()["replayed"]);self.assertEqual(self.state.version,1)

    def test_idempotency_conflict(self):
        self.apply();p=copy.deepcopy(self.patch);p['ops'][0]['title']='changed';self.rejected(p,'idempotency_conflict')

    def test_future_reference(self):
        p=copy.deepcopy(self.patch);p['ops'][0]['refs']=['future'];self.rejected(p,'invalid_evidence')

    def test_cross_scope(self):
        p=copy.deepcopy(self.patch);p['scope']='another';self.rejected(p,'scope_or_request_mismatch')

    def test_wrong_request(self):
        p=copy.deepcopy(self.patch);p['request_hash']='other';self.rejected(p)

    def test_wrong_version(self):
        p=copy.deepcopy(self.patch);p['base_version']=2;self.rejected(p,'stale_version')

    def test_boolean_version(self):
        p=copy.deepcopy(self.patch);p['base_version']=False;self.rejected(p,'stale_version')

    def test_unauthorized_operation(self):
        p=copy.deepcopy(self.patch);p['ops'][0]['op']='approve';self.rejected(p,'unsupported_operation')

    def test_injected_field(self):
        p=copy.deepcopy(self.patch);p['ops'][0]['approved']=True;self.rejected(p,'invalid_operation_fields')

    def test_invalid_parent(self):
        p=copy.deepcopy(self.patch);p['ops'][0]['parent']='missing';self.rejected(p,'invalid_parent')

    def test_nonstr_parent(self):
        p=copy.deepcopy(self.patch);p['ops'][0]['parent']=[];self.rejected(p,'invalid_parent')

    def test_atomic_batch(self):
        p=copy.deepcopy(self.patch);bad=copy.deepcopy(p['ops'][0]);bad['id']='second';bad['refs']=['future'];p['ops'].append(bad);self.rejected(p)

    def test_attempt_parent_rules(self):
        p=copy.deepcopy(self.patch);p['ops']=[dict(op='open_attempt',id='a',parent='goal',title='analysis',refs=['fixture:E1']),dict(op='upsert_cluster',id='c',parent='a',title='cluster',refs=['fixture:E1'])]
        self.apply(p);self.assertEqual(self.state.nodes['c']['parent'],'a')

    def test_close_status_not_official_completion(self):
        p=copy.deepcopy(self.patch);p['ops']=[dict(op='open_attempt',id='a',parent='goal',title='analysis',refs=['fixture:E1']),dict(op='close_attempt',id='a',status='completed',refs=['fixture:E1'])];self.rejected(p)

    def test_close_attempt(self):
        p=copy.deepcopy(self.patch);p['ops']=[dict(op='open_attempt',id='a',parent='goal',title='analysis',refs=['fixture:E1']),dict(op='close_attempt',id='a',status='blocked',refs=['fixture:E1'])]
        self.apply(p);self.assertEqual(self.state.nodes['a']['status'],'blocked')

    def test_stable_prefix_locked(self):
        self.apply();p=response(batch='b2',request='r2',version=1,refs=['fixture:E2'])
        with self.assertRaisesRegex(PatchError,'stable_prefix_locked'):self.state.apply(p,'b2','r2',['fixture:E1','fixture:E2'],['fixture:E2'])

    def test_duplicate_attempt(self):
        p=copy.deepcopy(self.patch);op=dict(op='open_attempt',id='a',parent='goal',title='analysis',refs=['fixture:E1']);p['ops']=[op,dict(op)];self.rejected(p,'node_identity_conflict')

    def test_later_attempt_close_appends_without_rewriting_history(self):
        p=copy.deepcopy(self.patch);p['ops']=[dict(op='open_attempt',id='a',parent='goal',title='analysis',refs=['fixture:E1'])]
        self.apply(p)
        close=response(batch='b2',request='r2',version=1);close['ops']=[dict(op='close_attempt',id='a',status='blocked',refs=['fixture:E2'])]
        self.state.apply(close,'b2','r2',['fixture:E1','fixture:E2'],['fixture:E2'])
        self.assertEqual(self.state.nodes['a']['status'],'blocked');self.assertEqual(self.state.snapshot(1)['a']['status'],'open')
        self.assertEqual(len(self.state.nodes['a']['status_history']),2)

    def test_cycle_defense(self):
        self.state.nodes['goal']['parent']='goal'
        self.rejected(self.patch,'cycle')

    def test_node_limit(self):
        p=copy.deepcopy(self.patch);p['ops']=[dict(p['ops'][0],id='c'+str(i)) for i in range(31)];self.rejected(p,'invalid_ops')


@unittest.skipUnless(shutil.which('node'),'Node required')
class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        f=write_fixtures(self.root/'fixtures');self.dataset=self.root/'dataset'
        build_dataset([dict(id='case',source=str(f['boundary']),turn=1,split='synthetic'),dict(id='long',source=str(f['boundary']),turn=2,split='synthetic'),dict(id='gap',source=str(f['malformed']),turn=1,split='synthetic')],self.dataset)
        self.samples=load_samples(self.dataset)

    def tearDown(self):self.temp.cleanup()

    def test_prefix_invariance(self):
        script=PREFIX+"""const s=x;let n=0;for(const cutoff of [...new Set(s.events.map(e=>e.r))])for(const v of ['A','B']){const full=ReportCore.project(s.events,cutoff,v,s.gaps),prefix=ReportCore.project(s.events.filter(e=>e.r<=cutoff),cutoff,v,s.gaps);if(JSON.stringify(full)!==JSON.stringify(prefix))throw Error('prefix mismatch');n++;}process.stdout.write(JSON.stringify({checks:n}));"""
        self.assertGreater(node_json(script,self.samples[0])['checks'],30)

    def test_append_future_does_not_change_past(self):
        s=self.samples[0];s['future']=dict(id='future',r=9999,k='tool/result',cid='call-x',turn=1,error=True,output='future error')
        script=PREFIX+"const cutoff=10,a=ReportCore.project(x.events,cutoff,'B',x.gaps),b=ReportCore.project([...x.events,x.future],cutoff,'B',x.gaps);process.stdout.write(JSON.stringify({same:JSON.stringify(a)===JSON.stringify(b)}));"
        self.assertTrue(node_json(script,s)['same'])

    def test_late_duplicate_not_visible_early(self):
        script=PREFIX+"const a=ReportCore.project(x.events,9,'A',[]),b=ReportCore.project(x.events,999,'A',[]);process.stdout.write(JSON.stringify({early:a.counts.ambiguous,late:b.counts.ambiguous}));"
        result=node_json(script,self.samples[0]);self.assertLess(result['early'],result['late'])

    def test_wait_timeout_and_missing_coverage(self):
        result=node_json(PREFIX+"process.stdout.write(JSON.stringify(ReportCore.project(x.events,999,'B',x.gaps)));",self.samples[0])
        self.assertTrue(any(a['state']=='waiting_timeout' for a in result['actions']))
        self.assertEqual(result['counts']['calls'],6)
        self.assertTrue(any(a['state']=='unmatched' for a in result['actions']))

    def test_todo_anchors(self):
        batches=batches_for(self.samples[0]);self.assertTrue(any('todo/write' in b['reasons'] for b in batches))

    def test_todo_pending_not_committed(self):
        events=[dict(id='c',r=1,k='tool/call',turn=1,cid='todo',tool='todo_write',todos=[dict(content='work',status='in_progress')]),
                dict(id='result',r=2,k='tool/result',turn=1,cid='todo',error=False,output='ok')]
        script=PREFIX+"const a=ReportCore.project(x,1,'B',[]),b=ReportCore.project(x,2,'B',[]);process.stdout.write(JSON.stringify({a:a.todo[0].state,b:b.todo[0].state}));"
        self.assertEqual(node_json(script,events),dict(a='pending_submission',b='model_submitted'))

    def test_native_and_submitted_todo_same_content_collapses_sources(self):
        todos=[dict(content='inspect',status='in_progress')]
        events=[dict(id='call',r=1,k='tool/call',turn=1,cid='todo',tool='todo_write',todos=todos),
                dict(id='native',r=2,k='todo/write',todos=todos),dict(id='result',r=3,k='tool/result',turn=1,cid='todo',error=False)]
        p=node_json(PREFIX+"process.stdout.write(JSON.stringify(ReportCore.project(x,3,'B',[])));",events)
        self.assertEqual(len(p['todo']),1);self.assertEqual(p['todo'][0]['state'],'native')
        self.assertEqual(set(p['todo'][0]['refs']),{'call','native','result'});self.assertEqual(p['counts']['calls'],1)

    def test_error_streak_is_explicit(self):
        events=[]
        for i in range(3):
            events.extend([dict(id='c'+str(i),r=i*2+1,k='tool/call',turn=1,cid=str(i),tool='pwsh'),dict(id='r'+str(i),r=i*2+2,k='tool/result',turn=1,cid=str(i),error=True,output='Error connection refused')])
        p=node_json(PREFIX+"process.stdout.write(JSON.stringify(ReportCore.project(x,99,'A',[])));",events)
        self.assertEqual(sum(s['kind']=='same_error' for s in p['signals']),1)
        for e in events:
            if e['k']=='tool/result':e['error']=False
        p=node_json(PREFIX+"process.stdout.write(JSON.stringify(ReportCore.project(x,99,'A',[])));",events)
        self.assertFalse(any(s['kind']=='same_error' for s in p['signals']))

    def test_same_file_rounds_require_explicit_match(self):
        events=[]
        for i in range(3):
            n=i*4
            events.extend([dict(id='e'+str(i),r=n+1,k='tool/call',turn=1,cid='e'+str(i),tool='edit',target='a.py'),
             dict(id='er'+str(i),r=n+2,k='tool/result',turn=1,cid='e'+str(i),error=False),
             dict(id='t'+str(i),r=n+3,k='tool/call',turn=1,cid='t'+str(i),tool='pwsh',command='pytest a.py'),
             dict(id='tr'+str(i),r=n+4,k='tool/result',turn=1,cid='t'+str(i),error=True,output='assertion failed')])
        p=node_json(PREFIX+"process.stdout.write(JSON.stringify(ReportCore.project(x,99,'A',[])));",events)
        self.assertTrue(any(s['kind']=='edit_fail_rounds' for s in p['signals']))
        for e in events:
            if 'command' in e:e['command']='pytest unrelated.py'
        p=node_json(PREFIX+"process.stdout.write(JSON.stringify(ReportCore.project(x,99,'A',[])));",events)
        self.assertFalse(any(s['kind']=='edit_fail_rounds' for s in p['signals']))

    def test_caption_does_not_apply_forever(self):
        events=[dict(id='text',r=1,k='model_text',step=1,text='Investigating'),dict(id='c',r=200,k='tool/call',turn=1,step=20,cid='c',tool='read',target='a')]
        p=node_json(PREFIX+"process.stdout.write(JSON.stringify(ReportCore.project(x,200,'B',[])));",events)
        self.assertEqual(p['chapters'][0]['origin'],'规则分组')

    def test_capture_gap_not_leaked_from_end(self):
        s=self.samples[0];s['gaps']=[dict(kind='end_gap',visible_at=1000)]
        p=node_json(PREFIX+"process.stdout.write(JSON.stringify(ReportCore.project(x.events,10,'A',x.gaps)));",s)
        self.assertEqual(p['gaps'],[])

    def test_record_atomic_and_shared_packets(self):
        for s in self.samples:
            batches=batches_for(s);flatten=[]
            for b in batches:
                delta=[e for e in s['events'] if b['after']<e['r']<=b['cutoff']];flatten.extend(e['id'] for e in delta)
                self.assertEqual(b['c']['common'],b['d']['common']);self.assertEqual(b['c']['batch_id'],b['d']['batch_id'])
                self.assertLessEqual(len(wire(b['d']))+SKELETON_LIMIT,INPUT_LIMIT)
                self.assertLessEqual(len(wire(b['d']['reasoning'])),REASON_LIMIT)
                self.assertEqual(b['c']['reasoning'],[])
            self.assertEqual(flatten,[e['id'] for e in s['events']])

    def test_long_unicode_sampling_retains_source_spans(self):
        e=dict(id='long',reason_full='探索推理很长。'*4000)
        item=reason_extract(e,750);self.assertIsNotNone(item);self.assertLessEqual(len(wire(item)),750)
        for span in item['spans']:self.assertEqual(span['text'],e['reason_full'][span['start']:span['end']])

    def test_too_large_is_explicit(self):
        e=dict(id='a',r=1,k='tool/result',diffs=[dict(path='x'*20000)])
        _,_,budget=templates('s',dict(id='b',after=0,cutoff=1),[e]);self.assertEqual(budget['status'],'packet_too_large');self.assertEqual(budget['planned_slots'],0)

    def test_no_text_falls_back(self):
        value=dict(events=[dict(id='s',r=1,k='tool/call',turn=1,cid='c',tool='read',target='a')],gaps=[])
        result=node_json(PREFIX+"process.stdout.write(JSON.stringify(ReportCore.project(x.events,1,'B',[])));",value)
        self.assertEqual(result['chapters'][0]['origin'],'规则分组')

    def test_html_self_contained_safe_data_and_no_private_key(self):
        before=file_hash(self.dataset/'dataset_manifest.json')
        result=build_report(self.dataset,self.root/'report');html=(self.root/'report/report.html').read_text('utf-8')
        self.assertEqual(result['api_calls'],0);self.assertNotIn('reason_full',html)
        self.assertNotIn((self.dataset/'private/redaction.key').read_bytes().hex(),html)
        self.assertNotIn('<script src=',html);self.assertNotIn('fetch(',html);self.assertLess(result['html_bytes'],8*1024*1024)
        self.assertEqual(before,file_hash(self.dataset/'dataset_manifest.json'))

    def test_xss_text_is_json_escaped(self):
        source=self.root/'evil.jsonl';source.write_bytes(wire(dict(type='turn/start',data=dict(turn=1)))+b'\n'+wire(dict(type='user/message',data=dict(turn=1,content='</script><script>window.PWNED=1</script>')))+b'\n'+wire(dict(type='turn/end',data=dict(turn=1)))+b'\n')
        d=self.root/'evil-data';build_dataset([dict(id='evil',source=str(source),turn=1,split='synthetic')],d)
        build_report(d,self.root/'evil-report');html=(self.root/'evil-report/report.html').read_text('utf-8')
        self.assertNotIn('</script><script>window.PWNED',html);self.assertIn('\\u003c/script',html)

    def test_overlap_rejected(self):
        with self.assertRaises(ValueError):build_report(self.dataset,self.dataset/'report')

    def test_no_output_overwrite(self):
        build_report(self.dataset,self.root/'report')
        with self.assertRaises(FileExistsError):build_report(self.dataset,self.root/'report')

    def test_tampered_input_rejected(self):
        p=self.dataset/'samples/case/events.redacted.jsonl';p.write_bytes(b'{}\n')
        with self.assertRaisesRegex(ValueError,'hash mismatch'):build_report(self.dataset,self.root/'report')

    def test_dom_interactions(self):
        build_report(self.dataset,self.root/'report')
        p=subprocess.run([shutil.which('node'),str(ROOT/'tests/offline_dom_driver.cjs'),str(ROOT),str(self.root/'report/report.html')],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        self.assertEqual(p.returncode,0,p.stderr.decode('utf-8','replace'));self.assertTrue(json.loads(p.stdout)['ok'])


if __name__=='__main__':unittest.main()
