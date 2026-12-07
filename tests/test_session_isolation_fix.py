# coding: utf-8
import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from store import BridgeStore,atomic_write_json


class SessionIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.ws=Path(self.tmp.name)/'ws';self.ws.mkdir()
        self.s=BridgeStore(Path(self.tmp.name)/'runtime');self.rt=self.s.tasks;self.i=0
    def tearDown(self):self.tmp.cleanup()
    def task(self):
        h=self.rt.register('owner',workspace_dir=str(self.ws));tid=self.rt.create(h['host_key'],'task','goal','create',0)['task_id']
        b=self.rt.binding(h['host_key']);self.rt.acknowledge(h['host_key'],b['host']['binding_revision'],False,'test-runtime')
        return tid,h['host_key']
    def test_paused_legacy_not_adopted_by_new_external_session(self):
        old=self.s.create_session(workspace_dir=str(self.ws));old['breakpoint'].update(status='paused',active_checkpoint_id='C01')
        self.s._save_meta_locked(old)
        new=self.s.resolve_or_create_session(external_session_id='new-chat',workspace_dir=str(self.ws))
        self.assertNotEqual(new['session_id'],old['session_id']);self.assertIsNone(self.s.get_session(old['session_id'])['external_session_id'])
    def test_no_external_id_fallback_does_not_adopt_paused(self):
        old=self.s.create_session(workspace_dir=str(self.ws));old['breakpoint']['status']='paused';self.s._save_meta_locked(old)
        new=self.s.resolve_or_create_session(workspace_dir=str(self.ws));self.assertNotEqual(new['session_id'],old['session_id'])
    def test_sql_task_excluded_even_when_json_omits_task_id(self):
        tid,host=self.task();raw=json.loads(self.s._meta_path(tid).read_text(encoding='utf-8'));raw['breakpoint'].update(status='running',active_checkpoint_id=None)
        self.assertNotIn('task_id',raw)
        with patch.object(self.s,'list_sessions',return_value=[raw]):new=self.s.resolve_or_create_session(external_session_id='new-chat',workspace_dir=str(self.ws))
        self.assertNotEqual(new['session_id'],tid)
    def test_sql_task_not_matched_as_legacy_exact_external_owner(self):
        tid,host=self.task();raw=json.loads(self.s._meta_path(tid).read_text(encoding='utf-8'));raw.update(external_session_id='new-chat',workflow={'phase':'paused'})
        with patch.object(self.s,'list_sessions',return_value=[raw]):new=self.s.resolve_or_create_session(external_session_id='new-chat',workspace_dir=str(self.ws))
        self.assertNotEqual(new['session_id'],tid)
    def test_active_task_on_other_host_cannot_intercept_free_chat(self):
        tid,host=self.task();pre=self.rt.pre(dict(external_session_id='fresh',workspace_dir=str(self.ws),call_id='call',tool_name='pwsh',tool_input={}))
        self.assertTrue(pre['allow']);self.assertIsNone(pre['task_id']);self.assertIsNone(pre['workflow'])
    def test_stop_clears_sql_and_json_breakpoint_preserves_card(self):
        tid,host=self.task();card=self.s.planning.plan(tid,[dict(step_id='S1',title='检查',done_when='完成')],0)
        b=self.rt.binding(host);self.rt.action(tid,'stop','stop',b['host']['binding_revision'],b['host']['active_run_id'])
        for meta in [self.s.get_session(tid),json.loads(self.s._meta_path(tid).read_text(encoding='utf-8'))]:
            self.assertEqual(meta['breakpoint']['status'],'finished');self.assertIsNone(meta['breakpoint']['active_checkpoint_id'])
        self.assertEqual(self.s.get_card(tid,card['checkpoint_id'])['decision']['action'],'task_stop')
        b=self.rt.binding(host);self.rt.acknowledge(host,b['host']['binding_revision'],False,'test-runtime')
        self.assertEqual(self.rt.binding(host)['mode'],'inactive')
    def test_suspend_then_resume_resets_breakpoint_for_new_run(self):
        tid,host=self.task();b=self.rt.binding(host);self.rt.action(tid,'suspend','suspend',b['host']['binding_revision'],b['host']['active_run_id'])
        b=self.rt.binding(host);self.rt.acknowledge(host,b['host']['binding_revision'],False,'test-runtime')
        self.assertEqual(self.s.get_session(tid)['breakpoint']['status'],'finished')
        b=self.rt.binding(host);self.rt.action(tid,'resume','resume',b['host']['binding_revision'])
        b=self.rt.binding(host);self.rt.acknowledge(host,b['host']['binding_revision'],False,'test-runtime')
        self.assertEqual(self.s.get_session(tid)['breakpoint']['status'],'running')
    def test_fresh_running_placeholder_remains_adoptable(self):
        old=self.s.create_session(workspace_dir=str(self.ws));new=self.s.resolve_or_create_session(external_session_id='fresh',workspace_dir=str(self.ws))
        self.assertEqual(old['session_id'],new['session_id'])


if __name__=='__main__':unittest.main()
