import json
import unittest
from offline_trace.dataset import Redactor
from distiller.privacy import discover,redact_export


class CookieRegressionTests(unittest.TestCase):
    def clean(self,value):
        r=Redactor(b'k'*32);discover(r,value);return redact_export(r,value)

    def test_semicolon_after_already_masked_cookie(self):
        text='cookie: "[COOKIE#0123456789abcdef]"; csrftoken=COOKIE_SENTINEL_LONG_123; sessionid=SESSION_SENTINEL_LONG_123'
        out=self.clean(text)
        self.assertNotIn('COOKIE_SENTINEL',out);self.assertNotIn('SESSION_SENTINEL',out)
        self.assertIn('[CSRFTOKEN#',out);self.assertIn('[SESSIONID#',out)

    def test_structured_keys_and_repeated_bare_value(self):
        r=Redactor(b'k'*32)
        raw={'headers':{'csrftoken':'SENTINEL_KNOWN_COOKIE_123'},'text':'repeat SENTINEL_KNOWN_COOKIE_123'}
        discover(r,raw);out=redact_export(r,raw)
        self.assertNotIn('SENTINEL_KNOWN_COOKIE',json.dumps(out))

    def test_embedded_json(self):
        out=self.clean(json.dumps({'sessionid':'SENTINEL_JSON_COOKIE_123'}))
        self.assertNotIn('SENTINEL_JSON_COOKIE',out)

    def test_short_labeled_cookie_is_still_masked(self):
        self.assertNotIn('=abc',self.clean('csrftoken=abc; other=x'))

    def test_idempotent_and_stable(self):
        r=Redactor(b'k'*32);x='csrftoken=STABLE_SENTINEL_123'
        discover(r,x);a=redact_export(r,x)
        self.assertEqual(a,redact_export(r,a));self.assertEqual(a,self.clean(x))

    def test_distinct_experiment_keys(self):
        a=Redactor(b'a'*32);b=Redactor(b'b'*32);x='sessionid=STABLE_SENTINEL_123'
        discover(a,x);discover(b,x)
        self.assertNotEqual(redact_export(a,x),redact_export(b,x))

    def test_runtime_session_identity_not_a_cookie(self):
        value={'session_id':'runtime-session-identity','criterion_refs':['sessionid_missing']}
        self.assertEqual(self.clean(value),value)


if __name__=='__main__':unittest.main()
