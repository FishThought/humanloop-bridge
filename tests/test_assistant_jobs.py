import copy
import json
import time
import unittest
from unittest.mock import patch
from tests.step35_fixture import Fixture


class AssistantTests(unittest.TestCase):
    def setUp(self):self.f=Fixture();self.a=self.f.rt.assistant
    def tearDown(self):self.f.close()
    def enabled(self):self.a.change(self.f.tid,'settings',self.f.body(enabled=True,consent_model_calls=True))
    def context(self):return self.a.context(self.f.tid)
    def job(self):
        with self.f.rt.tx():return self.a.enqueue(self.f.tid,self.context(),False)
    def output(self,j):
        return dict(context_id=j['context_id'],suggestions=[dict(kind='advisory',text='保持接口兼容',scope=[],check={},reason='不影响调用方',example='改名导致调用失败',evidence_refs=[],uncertainty='尚未核对调用方')],clarification=None)
    def test_default_disabled_and_explicit_consent(self):
        self.assertFalse(self.a.settings(self.f.tid)['enabled'])
        with self.assertRaisesRegex(ValueError,'consent'):self.a.change(self.f.tid,'settings',self.f.body(enabled=True))
        with self.assertRaisesRegex(ValueError,'disabled'):
            self.a.change(self.f.tid,'jobs',self.f.body(purpose='contract_draft',context_id=self.context()['context_id'],confirm_additional_cost=True))
    def test_unknown_purpose_is_explicitly_rejected(self):
        self.enabled()
        with self.assertRaisesRegex(ValueError,'purpose_unknown'):
            self.a.change(self.f.tid,'jobs',self.f.body(purpose='unknown_review',context_id=self.context()['context_id'],confirm_additional_cost=True))
    def test_no_messages_or_arbitrary_descriptor(self):
        with self.assertRaisesRegex(ValueError,'unknown_fields'):
            self.a.change(self.f.tid,'jobs',self.f.body(messages=['inject']))
    def test_suggestions_unconfirmed_refs_and_authority_rejected(self):
        j=self.job();o=self.output(j)
        good=self.a.validate_output(j,o);self.assertFalse(good['activates_contract'])
        self.assertEqual(self.f.rt.contracts.current(self.f.tid)['version'],0)
        for bad in [dict(o,suggestions=[dict(o['suggestions'][0],verified=True)]),dict(o,suggestions=[dict(o['suggestions'][0],evidence_refs=['bogus'])]),dict(o,suggestions=[dict(o['suggestions'][0],scope=['secret'])])]:
            with self.assertRaises(ValueError):self.a.validate_output(j,bad)
    def test_private_key_persistent_redaction(self):
        ctx=dict(self.context(),objective='sessionid=superprivatecookie')
        a=self.a.redact(ctx);b=self.a.redact(ctx)
        self.assertEqual(a,b);self.assertNotIn('superprivatecookie',json.dumps(a))
        self.assertNotIn('reader-facts.key',json.dumps(self.a.state(self.f.tid)))
    def test_singleflight_and_unknown_dispatch_not_resent(self):
        j=self.job()
        with self.assertRaisesRegex(ValueError,'singleflight'):self.job()
        with self.f.rt.tx():j.update(state='running',dispatched=True,created_at=time.time()-100);self.a.save(j)
        self.assertEqual(self.a.job(self.f.tid,j['job_id'])['state'],'unconfirmed')
    def test_two_question_budget_and_idempotent_answer(self):
        j=self.job();o=self.output(j);o['clarification']=dict(question='更关心什么？',options=[dict(id='a',label='速度'),dict(id='b',label='内存')])
        j['result']=self.a.validate_output(j,o)
        with self.f.rt.tx():
            for _ in range(3):self.a.publish_question(j)
        s=self.a.state(self.f.tid);self.assertEqual(s['settings']['rounds'],2);self.assertEqual(len(s['questions']),2)
        b=self.f.body(question_id=s['questions'][0]['question_id'],answer_id='skip')
        self.assertEqual(self.a.change(self.f.tid,'answers',b),self.a.change(self.f.tid,'answers',b))
        self.assertEqual(self.f.store.planning.get(self.f.tid)['phase'],'running')
    def test_settings_idempotence_and_context_stale(self):
        b=self.f.body(enabled=True,consent_model_calls=True)
        self.assertEqual(self.a.change(self.f.tid,'settings',b),self.a.change(self.f.tid,'settings',b))
        with self.assertRaisesRegex(ValueError,'context_stale'):
            self.a.change(self.f.tid,'jobs',self.f.body(purpose='contract_draft',context_id='bad',confirm_additional_cost=True))

if __name__=='__main__':unittest.main()
