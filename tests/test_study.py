import copy,json,subprocess,time,unittest
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from tests.study_fixture import StudyReader,report_for
from tests.step35_fixture import Fixture
from server import BridgeServer
from contracts import digest,wire


class StudyTests(unittest.TestCase):
    def setUp(self):
        self.r=StudyReader();self.f=Fixture();self.bound=report_for(self.f,self.r)
        cfg={'source':dict(snapshot_db_path=str(self.r.store.path),parent_task_id=self.f.tid,native_binding=self.bound['origin'],scope_id=self.r.values[-1]['scope_id'])}
        self.srv=BridgeServer(port=0,data_dir=self.f.store.data_dir,auth_enabled=False,reader_sources=cfg);self.srv.start_background()
        self.rt=self.srv.app.store.tasks;self.sid=self.r.values[-1]['snapshot_id'];self.node=None;self.count=0
    def tearDown(self):
        if self.node:self.node.terminate();self.node.communicate(timeout=10)
        for w in list(self.rt.assistant.workers.values()):w.join(timeout=10)
        self.srv.close();self.f.close();self.r.close()
    def api(self,action,body=None,query=''):
        req=Request(self.srv.base_url+'/api/readers/source/study/'+action+query,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        try:
            with urlopen(req,timeout=15) as r:return r.status,json.load(r)
        except HTTPError as e:return e.code,json.load(e)
    def req(self,**kw):self.count+=1;return dict(request_id='study-req-'+str(self.count),**kw)
    def start(self,familiarity='novice'):
        code,c=self.api('candidates',query='?snapshot_id='+self.sid);self.assertEqual(code,200,c);self.assertTrue(c['eligible'],c);self.assertTrue(c['candidates'],c)
        b=self.req(snapshot_id=self.sid,pivot_id=c['candidates'][0]['pivot_id'],familiarity=familiarity)
        code,s=self.api('sessions',b);self.assertEqual(code,200,s);return s,b
    def state(self,s):return self.api('state',query='?session_id='+s['session_id'])[1]
    def predict(self,s):
        code,v=self.api('predict',self.req(session_id=s['session_id'],prediction='先检查已有线索是否足够，再决定是否换路'));self.assertEqual(code,200,v)
    def bridge(self,mode='good'):
        directory=self.f.store.data_dir/'assistant-jobs'
        self.node=subprocess.Popen(['node','tests/study_mock_bridge.mjs',str(directory),mode],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
        self.assertTrue(json.loads(self.node.stdout.readline())['ready'])
    def job(self,s,purpose='study_guide_generate',turn=None,request=None):
        b=dict(request_id=request or self.req()['request_id'],session_id=s['session_id'],purpose=purpose,learner_turn=turn,confirm_additional_cost=True)
        code,j=self.api('jobs',b);self.assertEqual(code,200,j);return j['job'],b
    def wait(self,s,j):
        end=time.monotonic()+15
        while time.monotonic()<end:
            state=self.state(s);job=next((x for x in state.get('jobs',[]) if x['job_id']==j['job_id']),None)
            if job and job['state'] not in ('queued','running','cancel_requested'):return job
            time.sleep(.04)
        self.fail('study mock did not settle: '+str(state))
    def test_prediction_prefix_has_no_after_and_no_automatic_jobs(self):
        s,b=self.start();text=json.dumps(s,ensure_ascii=False)
        self.assertNotIn('AFTER_SECRET',text);self.assertNotIn('after_cut',s);self.assertNotIn('recorded_transition',s);self.assertEqual(s['before_cut'],3)
        self.assertIn('BEFORE_ONLY',text);self.assertEqual(s['state'],'predicting')
        self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM assistant_jobs').fetchone()['n'],0)
        self.assertEqual(self.api('sessions',b)[1]['session_id'],s['session_id'])
    def test_prediction_immutable_separate_and_reveal_is_zero_token(self):
        s,_=self.start();body=self.req(session_id=s['session_id'],prediction='另一条合理路线')
        self.assertEqual(self.api('predict',body)[0],200);self.assertEqual(self.api('predict',body)[0],200)
        self.assertEqual(self.api('predict',self.req(session_id=s['session_id'],prediction='事后改口'))[0],409)
        state=self.state(s);self.assertEqual(state['after_cut'],5);self.assertIn('AFTER_SECRET',json.dumps(state,ensure_ascii=False))
        rows=self.rt.db.execute('SELECT kind,body FROM study_turns').fetchall();self.assertEqual([r['kind'] for r in rows],['prediction']);self.assertIn('另一条合理路线',rows[0]['body'])
        self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM assistant_jobs').fetchone()['n'],0)
    def test_unconfirmed_experimental_or_active_cases_do_not_start(self):
        self.srv.app.readers.sources['source'].pop('native_binding')
        code,c=self.api('candidates',query='?snapshot_id='+self.sid);self.assertEqual(code,200);self.assertFalse(c['eligible']);self.assertEqual(c['candidates'],[])
        code,r=self.api('sessions',self.req(snapshot_id=self.sid,pivot_id='a'*64,familiarity='novice'));self.assertEqual(code,403,r)
    def test_expert_default_no_quiz_and_skip_anytime(self):
        s,_=self.start('expert');self.assertEqual(s['state'],'comparing');self.assertIn('after',s);self.assertEqual(s['turns'][0]['kind'],'skipped')
        n,_=self.start();self.assertEqual(self.api('reveal',self.req(session_id=n['session_id']))[0],200);self.assertEqual(self.state(n)['state'],'comparing')
    def test_generate_and_two_followups_independently_metered_no_worker_effect(self):
        before=(self.f.ws/'a.py').read_bytes();binding=copy.deepcopy(self.f.rt.binding(self.f.host));self.bridge();s,_=self.start();self.predict(s)
        j,b=self.job(s);done=self.wait(s,j);self.assertEqual(done['state'],'succeeded',done);self.assertEqual(len(done['usage_attempts']),1)
        self.assertEqual(self.api('jobs',b)[1]['job']['job_id'],j['job_id'])
        for i in range(2):
            j,_=self.job(s,'study_guide_followup','我应该核对哪些证据？');self.assertEqual(self.wait(s,j)['state'],'succeeded')
        code,r=self.api('jobs',self.req(session_id=s['session_id'],purpose='study_guide_followup',learner_turn='再来一次',confirm_additional_cost=True));self.assertEqual(code,409,r)
        state=self.state(s);self.assertEqual(state['followups_used'],2);self.assertEqual(sum(t['kind']=='followup' for t in state['turns']),2)
        self.assertEqual(before,(self.f.ws/'a.py').read_bytes());self.assertEqual(binding,self.f.rt.binding(self.f.host));self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM deliveries').fetchone()['n'],0)
    def test_generate_before_prediction_or_without_consent_is_rejected(self):
        s,_=self.start()
        base=self.req(session_id=s['session_id'],purpose='study_guide_generate',learner_turn=None,confirm_additional_cost=True)
        self.assertEqual(self.api('jobs',base)[0],409);self.predict(s);base['request_id']='no-consent';base['confirm_additional_cost']=False;self.assertEqual(self.api('jobs',base)[0],400)
    def test_delete_removes_private_turns_context_jobs_and_idempotent_no_resurrection(self):
        s,create=self.start();self.predict(s);self.bridge();j,_=self.job(s);self.wait(s,j)
        b=self.req(session_id=s['session_id']);code,out=self.api('delete',b);self.assertEqual(code,200,out);self.assertEqual(self.api('delete',b)[1],out)
        for table in ('study_turns','study_contexts','study_sessions','assistant_usage','assistant_jobs'):self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM '+table).fetchone()['n'],0,table)
        self.assertEqual(self.api('sessions',create)[0],410);self.assertGreaterEqual(self.api('state',query='?session_id='+s['session_id'])[0],400)
    def test_unknown_output_and_future_refs_rejected_one_repair(self):
        self.bridge('invalid');s,_=self.start();self.predict(s);j,_=self.job(s);out=self.wait(s,j)
        self.assertEqual(out['state'],'failed',out);self.assertEqual(len(out['usage_attempts']),2);self.assertFalse(any(t['kind']=='explanation' for t in self.state(s)['turns']))
    def test_no_source_and_no_raw_input_or_cross_session_job(self):
        s,_=self.start();self.predict(s)
        self.assertEqual(self.api('predict',dict(self.req(session_id=s['session_id'],prediction='x'),messages=[]))[0],400)
        del self.srv.app.readers.sources['source'];state=self.state(s);self.assertTrue(state['stale']);self.assertIsNone(state['before']);self.assertNotIn('after',state)
        self.assertEqual(self.api('delete',self.req(session_id=s['session_id']))[0],200)

    def blocked(self):
        path=self.f.store.data_dir/'assistant-jobs/study-waiting-1';end=time.monotonic()+10
        while time.monotonic()<end and not path.exists():time.sleep(.02)
        self.assertTrue(path.exists())
    def test_delete_inflight_late_receipt_does_not_resurrect_private_rows(self):
        self.bridge('manual');s,_=self.start();self.predict(s);j,_=self.job(s);self.blocked()
        code,result=self.api('delete',self.req(session_id=s['session_id']));self.assertEqual(code,200,result)
        for worker in list(self.rt.assistant.workers.values()):worker.join(timeout=8)
        for table in ('study_turns','study_contexts','study_sessions','assistant_usage','assistant_jobs'):
            self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM '+table).fetchone()['n'],0,table)
    def test_cancel_and_singleflight_do_not_advance_followup_budget(self):
        self.bridge('manual');s,_=self.start();self.predict(s);j,_=self.job(s);self.blocked()
        code,result=self.api('jobs',self.req(session_id=s['session_id'],purpose='study_guide_followup',learner_turn='第一轮',confirm_additional_cost=True))
        self.assertEqual(code,409,result);self.assertEqual(self.state(s)['followups_used'],0)
        other,_=self.start();self.assertEqual(self.api('cancel',self.req(session_id=other['session_id'],job_id=j['job_id']))[0],400)
        self.assertEqual(self.api('cancel',self.req(session_id=s['session_id'],job_id=j['job_id']))[0],200)
        self.assertEqual(self.wait(s,j)['state'],'cancelled_unknown_upstream')
    def test_failure_rounds_are_reserved_once_and_third_is_rejected(self):
        self.bridge('invalid');s,_=self.start();self.predict(s)
        for i in range(2):
            j,b=self.job(s,'study_guide_followup','我可以先查什么？');self.assertEqual(self.wait(s,j)['state'],'failed')
            self.assertEqual(self.api('jobs',b)[1]['job']['job_id'],j['job_id']);self.assertEqual(self.state(s)['followups_used'],i+1)
        self.assertEqual(self.api('jobs',self.req(session_id=s['session_id'],purpose='study_guide_followup',learner_turn='第三轮',confirm_additional_cost=True))[0],409)
    def test_repair_metered_and_prediction_redacted_only_in_model_export(self):
        s,_=self.start();prediction='检查 sessionid=STUDY_SECRET42 和 csrftoken=STUDY_CSRF42'
        self.assertEqual(self.api('predict',self.req(session_id=s['session_id'],prediction=prediction))[0],200)
        self.bridge('repair');j,_=self.job(s);done=self.wait(s,j);self.assertEqual(done['state'],'succeeded',done);self.assertEqual(len(done['usage_attempts']),2)
        for file in (self.f.store.data_dir/'assistant-jobs').glob('study-received-*.json'):
            text=file.read_text(encoding='utf-8');self.assertNotIn('STUDY_SECRET42',text);self.assertNotIn('STUDY_CSRF42',text)
        self.assertEqual(next(t['text'] for t in self.state(s)['turns'] if t['kind']=='prediction'),prediction)
    def test_historical_prefix_cannot_be_substituted_by_later_full_tree(self):
        first=self.r.values[0]['snapshot_id'];self.r.store.db.execute('DELETE FROM snapshots WHERE id=?',(first,));self.r.store.db.commit()
        code,c=self.api('candidates',query='?snapshot_id='+self.sid);self.assertEqual(code,200,c);self.assertTrue(c['eligible']);self.assertEqual(c['candidates'],[])
        self.assertIn('no_persisted_before_after_pair',c['reason_codes'])
    def test_before_facts_or_acceptance_change_invalidates_session_and_replayed_create(self):
        s,b=self.start();row=self.r.store.db.execute('SELECT body FROM reader_facts WHERE snapshot_id=?',(self.r.values[0]['snapshot_id'],)).fetchone()
        facts=json.loads(row[0]);facts['tool_outcomes']=[dict(seq=2,source_refs=['E2:0'],execution='CHANGED_FACT')]
        self.r.store.db.execute('UPDATE reader_facts SET body=?,hash=? WHERE snapshot_id=?',(wire(facts),digest(facts),self.r.values[0]['snapshot_id']));self.r.store.db.commit()
        self.assertTrue(self.state(s)['stale']);self.assertTrue(self.api('sessions',b)[1]['stale'])
        self.assertGreaterEqual(self.api('predict',self.req(session_id=s['session_id'],prediction='不能提交旧上下文'))[0],400)
    def test_auth_and_unknown_client_purpose_do_not_open_old_task_fence(self):
        s,_=self.start();self.predict(s)
        self.assertEqual(self.api('jobs',self.req(session_id=s['session_id'],purpose='contract_draft',learner_turn=None,confirm_additional_cost=True))[0],400)
        self.srv.app.auth_enabled=True;self.srv.app.auth_token='fixture-study-private'
        self.assertEqual(self.api('state',query='?session_id='+s['session_id'])[0],401)

    def test_missing_bridge_does_not_reserve_round_or_job(self):
        s,_=self.start();self.predict(s)
        code,r=self.api('jobs',self.req(session_id=s['session_id'],purpose='study_guide_followup',learner_turn='先核对什么？',confirm_additional_cost=True))
        self.assertEqual(code,503,r);self.assertEqual(self.state(s)['followups_used'],0)
        self.assertEqual(self.rt.db.execute('SELECT COUNT(*) n FROM assistant_jobs').fetchone()['n'],0)

    def test_experimental_contract_and_malformed_ids_cannot_enable_study(self):
        snapshot=copy.deepcopy(self.r.values[-1]);snapshot['contract']={'origin':'experiment_counterfactual'}
        self.r.store.db.execute('UPDATE snapshots SET body=?,hash=? WHERE id=?',(wire(snapshot),digest(snapshot),self.sid));self.r.store.db.commit()
        self.assertFalse(self.api('candidates',query='?snapshot_id='+self.sid)[1]['eligible'])
        self.assertEqual(self.api('candidates',query='?snapshot_id=bad')[0],400)
        self.assertEqual(self.api('delete',self.req(session_id=['bad']))[0],400)


if __name__=='__main__':unittest.main()
