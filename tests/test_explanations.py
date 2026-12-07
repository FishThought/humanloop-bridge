import copy,json,subprocess,time,unittest
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from unittest.mock import patch
from tests.step4_fixture import LocalReader,report_for
from tests.step35_fixture import Fixture
from server import BridgeServer
from contracts import digest,wire


class ExplanationTests(unittest.TestCase):
    def setUp(self):
        self.r=LocalReader();self.f=Fixture();self.bound=report_for(self.f,self.r)
        cfg=dict(source=dict(snapshot_db_path=str(self.r.store.path),parent_task_id=self.f.tid,native_binding=self.bound['origin'],scope_id=self.r.values[-1]['scope_id']))
        self.server=BridgeServer(port=0,data_dir=self.f.store.data_dir,auth_enabled=False,reader_sources=cfg);self.server.start_background();self.node=None
        self.service=self.server.app.store.tasks.explanations;self.assistant=self.server.app.store.tasks.assistant
        self.sid=self.r.values[-1]['snapshot_id'];self.directory=self.f.store.data_dir/'assistant-jobs'
    def tearDown(self):
        if self.node:self.node.terminate();self.node.communicate(timeout=10)
        for worker in list(self.assistant.workers.values()):worker.join(timeout=10)
        self.server.close();self.f.close();self.r.close()
    def api(self,action,body=None,snapshot=None):
        path='/api/readers/source/explanations/'+action
        if action=='state':path+='?snapshot_id='+(snapshot or self.sid)
        req=Request(self.server.base_url+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        try:
            with urlopen(req,timeout=10) as r:return r.status,json.load(r)
        except HTTPError as e:return e.code,json.load(e)
    def bridge(self,mode='good'):
        self.node=subprocess.Popen(['node','tests/step4b_mock_bridge.mjs',str(self.directory),mode],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
        self.assertEqual(json.loads(self.node.stdout.readline())['host'],'mock')
    def prepare(self,purpose='storyline_explain',**kw):
        b=dict(snapshot_id=self.sid,purpose=purpose,familiarity='novice',goal_mode='supervise',analogy_enabled=False);b.update(kw)
        if purpose=='evidence_explain':b.setdefault('node_id','C1');b.setdefault('evidence_refs',['E4:0'])
        status,r=self.api('context',b);self.assertEqual(status,200,r);return r['context']
    def submit(self,c,request='submit'):
        b=dict(request_id=request,purpose=c['purpose'],context_id=c['context_id'],confirm_additional_cost=True)
        status,r=self.api('jobs',b);self.assertEqual(status,200,r);return r['job'],b
    def wait(self,jid):
        end=time.monotonic()+18
        while time.monotonic()<end:
            status,r=self.api('state');self.assertEqual(status,200,r)
            j=next((x for x in r['jobs'] if x['job_id']==jid),None)
            if j and j['state'] not in ('queued','running','cancel_requested'):return j
            time.sleep(.04)
        self.fail('explanation fixture did not settle')
    def received(self):return list(self.directory.glob('received-*.json'))
    def blocked(self,n=1):
        end=time.monotonic()+10
        while time.monotonic()<end and not (self.directory/('waiting-'+str(n))).exists():time.sleep(.02)
        self.assertTrue((self.directory/('waiting-'+str(n))).exists())
    def test_closed_task_host_replacement_story_and_evidence_no_control_writes(self):
        self.f.rt.create(self.f.host,'next','next objective','next',self.f.rt.data('hosts',self.f.host)['binding_revision']);self.f.ack()
        binding=copy.deepcopy(self.f.rt.binding(self.f.host));before=(self.f.ws/'a.py').read_bytes();self.bridge()
        for i,purpose in enumerate(('storyline_explain','evidence_explain')):
            c=self.prepare(purpose);j=self.wait(self.submit(c,'send-'+str(i))[0]['job_id'])
            self.assertEqual(j['state'],'succeeded',j);self.assertFalse(j['stale'])
            self.assertEqual(j['result']['authority'],'advisory_explanation_not_verification');self.assertEqual(j['result']['verification_reality'],c['verification_reality'])
        self.assertEqual(binding,self.f.rt.binding(self.f.host));self.assertEqual(before,(self.f.ws/'a.py').read_bytes())
        self.assertEqual(self.f.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
        with self.assertRaises(ValueError):self.f.rt.controls.state(self.f.tid)
    def test_same_input_cache_hit_no_duplicate_usage_and_replay(self):
        self.bridge();c=self.prepare();one,b=self.submit(c);first=self.wait(one['job_id']);self.assertEqual(first['state'],'succeeded',first)
        self.assertEqual(len(first['usage_attempts']),1)
        self.assertEqual(self.api('jobs',b)[1]['job']['job_id'],first['job_id'])
        cached=self.wait(self.submit(c,'second')[0]['job_id']);self.assertTrue(cached['cache_hit']);self.assertEqual(cached['usage_attempts'],[])
        self.assertEqual(len(self.received()),1)
    def test_preferences_selection_and_model_route_do_not_share_cache(self):
        self.bridge();first=self.prepare();self.wait(self.submit(first,'base')[0]['job_id'])
        for i,kw in enumerate(({'familiarity':'expert'},{'goal_mode':'debug'},{'analogy_enabled':True})):
            b=dict(snapshot_id=self.sid,purpose='storyline_explain',familiarity='novice',goal_mode='supervise',analogy_enabled=False);b.update(kw)
            status,result=self.api('context',b);self.assertEqual(status,200,result)
            j=self.wait(self.submit(result['context'],'pref-'+str(i))[0]['job_id']);self.assertFalse(j.get('cache_hit',False),j)
        for node in ('A2','C1'):
            c=self.prepare('evidence_explain',node_id=node);j=self.wait(self.submit(c,'node-'+node)[0]['job_id']);self.assertFalse(j.get('cache_hit',False))
        (self.directory/'model-route.txt').write_text('fixture-v2')
        changed=self.wait(self.submit(first,'route-change')[0]['job_id']);self.assertFalse(changed.get('cache_hit',False))
        self.assertEqual(len(self.received()),7)
    def test_precise_node_ref_scope_and_unknown_browser_fields_rejected(self):
        base=dict(snapshot_id=self.sid,purpose='evidence_explain',familiarity='novice',goal_mode='supervise',node_id='C1')
        for extra in ({'evidence_refs':['E9999:1']},{'evidence_refs':['E2:0']},{'node_id':'invented'},{'raw':'private text'},{'messages':[]},{'path':'C:/private'}):
            self.assertGreaterEqual(self.api('context',dict(base,**extra))[0],400)
        self.assertEqual(self.f.rt.db.execute('SELECT COUNT(*) n FROM assistant_jobs').fetchone()['n'],0)
    def test_stable_redaction_before_native_export(self):
        snapshot=copy.deepcopy(self.r.values[-1]);snapshot['task']['effective_goal']={'text':'检查 sessionid=FIXTURECOOKIE42 和 csrftoken=FIXTURECSRF42'}
        self.r.store.db.execute('UPDATE snapshots SET body=?,hash=? WHERE id=?',(wire(snapshot),digest(snapshot),self.sid));self.r.store.db.commit()
        self.bridge();c=self.prepare();self.assertEqual(c['context_id'],self.prepare()['context_id'])
        self.assertEqual(self.wait(self.submit(c)[0]['job_id'])['state'],'succeeded')
        exported=self.received()[0].read_text(encoding='utf-8')
        for secret in ('FIXTURECOOKIE42','FIXTURECSRF42','reader-facts.key','auth.token'):self.assertNotIn(secret,exported)
        self.assertLessEqual(c['input_bytes'],24576)
    def test_one_repair_each_attempt_metered(self):
        self.bridge('repair');j=self.wait(self.submit(self.prepare())[0]['job_id'])
        self.assertEqual(j['state'],'succeeded',j);self.assertEqual(len(j['usage_attempts']),2)
        self.assertTrue(all(x['usage']['total_tokens']==50 for x in j['usage_attempts']))
    def test_unsupported_output_cannot_green_or_invent_refs(self):
        self.bridge('green');j=self.wait(self.submit(self.prepare())[0]['job_id'])
        self.assertEqual(j['state'],'failed',j);self.assertEqual(j['error'],'assistant.output_invalid');self.assertEqual(len(j['usage_attempts']),2)
        self.assertIn('verification_reality',j)
    def test_analogy_missing_boundary_rejected(self):
        self.bridge('bad_analogy');c=self.prepare(analogy_enabled=True)
        j=self.wait(self.submit(c)[0]['job_id']);self.assertEqual(j['state'],'failed',j)
    def test_analogy_four_elements_and_server_verification(self):
        self.bridge('analogy');c=self.prepare(analogy_enabled=True)
        j=self.wait(self.submit(c)[0]['job_id']);self.assertEqual(j['state'],'succeeded',j)
        self.assertIn('mismatch_boundary',j['result']['analogy']);self.assertFalse(j['result']['changes_verification'])
    def test_cancel_isolated_reader_owner_usage_unknown_not_zero(self):
        self.bridge('manual');j,_=self.submit(self.prepare());self.blocked()
        status,result=self.api('cancel',dict(request_id='cancel',job_id=j['job_id']));self.assertEqual(status,200,result)
        out=self.wait(j['job_id']);self.assertIn(out['state'],('cancelled_unknown_upstream','unconfirmed'))
        for attempt in out['usage_attempts']:
            if attempt['missing_usage']:self.assertIsNone(attempt['usage']['total_tokens'])
        self.assertEqual(self.f.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
    def test_source_removed_invalidates_and_no_wall_clock_ttl(self):
        c=self.prepare();owner='reader:source'
        with patch('explanation_service.time.time',return_value=time.time()+10000):self.assertTrue(self.service.assert_current(owner,c['context_id']))
        del self.server.app.readers.sources['source']
        self.assertFalse(self.service.status(owner,c['context_id'])['current']);self.assertGreaterEqual(self.api('jobs',dict(request_id='deleted',purpose=c['purpose'],context_id=c['context_id'],confirm_additional_cost=True))[0],400)
    def test_fact_hash_conflict_and_source_configuration_change_stale(self):
        c=self.prepare();owner='reader:source'
        self.r.store.db.execute("UPDATE reader_facts SET hash='invalid' WHERE snapshot_id=?",(self.sid,));self.r.store.db.commit()
        self.assertFalse(self.service.status(owner,c['context_id'])['current'])
    def test_singleflight_owner_distinct_and_4c_refused(self):
        self.bridge('manual');c=self.prepare();j,_=self.submit(c);self.blocked()
        self.assertEqual(self.api('jobs',dict(request_id='overlap',purpose=c['purpose'],context_id=c['context_id'],confirm_additional_cost=True))[0],409)
        self.assertNotIn('reader:source',self.f.rt.data('hosts',self.f.host).values())
        self.assertGreaterEqual(self.api('context',dict(snapshot_id=self.sid,purpose='study_guide_generate',familiarity='novice',goal_mode='review_study'))[0],400)
        self.api('cancel',dict(request_id='cancel-final',job_id=j['job_id']));self.wait(j['job_id'])

    def test_validator_rejects_invented_and_future_refs_and_unearned_green(self):
        self.server.app.readers.sources['source'].pop('native_binding')
        c=self.prepare();frozen=self.service.load('reader:source',c['context_id']);v=frozen['model_input']
        node=v['allowed_node_ids'][0];ref=v['node_evidence'][node][0]
        beat=dict(node_id=node,evidence_refs=[ref],observed_facts='存在过程记录',model_claims='',plain_interpretation='仍缺核验',missing_evidence='未记录验收凭证')
        good=dict(plain_summary='过程解读，不是验收',beats=[beat],analogy=None)
        job=dict(task_id='reader:source',context_id=c['context_id'],purpose='storyline_explain')
        self.assertFalse(self.service.validate_output(job,good)['verification_reality']['real_user_confirmed'])
        for key,value in (('node_id','invented'),('evidence_refs',['E9999:1']),('evidence_refs',['E1:999'])):
            bad=copy.deepcopy(good);bad['beats'][0][key]=value
            with self.assertRaises(ValueError):self.service.validate_output(job,bad)
        for extra in ({'verified':True},{'approved':True},{'acceptance_override':True}):
            with self.assertRaises(ValueError):self.service.validate_output(job,dict(good,**extra))
        bad=copy.deepcopy(good);bad['plain_summary']='任务已全部完成'
        with self.assertRaises(ValueError):self.service.validate_output(job,bad)
        bad=copy.deepcopy(good);bad['analogy']=dict(relation_mapping='映射',valid_scope='范围',mismatch_boundary='不能证明',evidence_refs=[ref])
        with self.assertRaises(ValueError):self.service.validate_output(job,bad)

    def test_source_removed_inflight_cannot_publish_success(self):
        self.bridge('manual');j,_=self.submit(self.prepare());self.blocked()
        del self.server.app.readers.sources['source'];self.node.stdin.write('{"release":1}\n');self.node.stdin.flush()
        out=self.wait(j['job_id']);self.assertTrue(out['stale']);self.assertIsNone(out.get('result'));self.assertEqual(len(self.received()),1)

    def test_oversize_context_rejected_without_model_dispatch(self):
        snapshot=copy.deepcopy(self.r.values[-1]);snapshot['task']['effective_goal']={'text':'目标'*15000}
        self.r.store.db.execute('UPDATE snapshots SET body=?,hash=? WHERE id=?',(wire(snapshot),digest(snapshot),self.sid));self.r.store.db.commit()
        code,out=self.api('context',dict(snapshot_id=self.sid,purpose='storyline_explain',familiarity='novice',goal_mode='supervise'))
        self.assertEqual(code,413,out);self.assertEqual(len(self.received()),0)

    def test_original_host_unavailable_fallback_only_registered_connected(self):
        with self.f.rt.tx():self.f.rt.db.execute("DELETE FROM verification_source_links WHERE source='source'")
        self.server.app.readers.sources['source']['native_binding']['external_session_id']='unavailable-original'
        self.f.rt.register('not-connected',workspace_dir=str(self.f.ws))
        self.bridge();self.assertTrue(self.api('state')[1]['explainer_available'])
        j=self.wait(self.submit(self.prepare())[0]['job_id']);self.assertEqual(j['state'],'succeeded',j)
        self.assertNotIn('not-connected',self.service.candidate_hosts('source'))

    def test_template_sha_change_does_not_reuse_cached_output(self):
        self.bridge();first=self.wait(self.submit(self.prepare())[0]['job_id']);self.assertEqual(first['state'],'succeeded')
        with self.assistant.rt.tx():
            # Same frozen input/route, but a different registered template identity must miss cache.
            cached=self.assistant.job('reader:source',first['job_id'])
            current=self.assistant.enqueue('reader:source',cached['input'],False,purpose=cached['purpose'])
            current.update(model_route=cached['model_route'],prompt_sha='f'*64)
            self.assertFalse(self.assistant.reuse_cached(current));current['state']='cancelled_unknown_upstream';self.assistant.save(current)

    def test_reader_explanation_routes_require_same_origin_auth(self):
        self.server.app.auth_enabled=True;self.server.app.auth_token='fixture-private-token'
        self.assertEqual(self.api('state')[0],401)
        self.assertEqual(self.api('context',dict(snapshot_id=self.sid,purpose='storyline_explain',familiarity='novice',goal_mode='supervise'))[0],401)
        self.assertEqual(len(self.received()),0)


if __name__=='__main__':unittest.main()
