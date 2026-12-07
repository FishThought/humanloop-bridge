import copy
import json
import unittest
from distiller.core import Distiller
from distiller.compression import project
from distiller.grouping import command_features
from distiller.packet import build_input
from distiller.batching import PacketBatcher
from distiller.signals import wire
from test_distiller import event,call,result,envelope


def engine(rows):
    e=Distiller(redaction_key=b'x'*32)
    for r in rows:e.ingest(envelope(r))
    return e


class CompressionTests(unittest.TestCase):
    def test_cd_environment_script_target(self):
        f=command_features('pwsh',dict(command="cd 'D:\\Task'; $env:PYTHONIOENCODING='utf-8'; python .\\work\\a.py 2>&1 | Select-Object -First 30"))
        self.assertEqual(f['compression_role'],'run')
        self.assertEqual(f['literal_paths'],['d:\\task\\work\\a.py'])
        self.assertTrue(f['output_filtered'])

    def test_here_string_file_then_script(self):
        text="cd 'D:\\Task'; $env:PYTHONIOENCODING='utf-8'\n@'\nprint('hello')\n'@ | Set-Content -Encoding utf8 work\\a.py\npython .\\work\\a.py"
        f=command_features('pwsh',dict(command=text))
        self.assertEqual(f['compression_role'],'script_build_run')
        self.assertIn('d:\\task\\work\\a.py',f['literal_paths'])

    def test_same_route_different_parameters_really_fold(self):
        e=engine([call(0,args=dict(command='curl https://example.test/a?page=1')),result(1,text='HTTP 403'),call(2,'b',args=dict(command='curl https://example.test/a?page=2')),result(3,'b','HTTP 302')])
        groups=project(e)
        self.assertEqual(len(groups),1)
        self.assertEqual(groups[0]['variant_count'],2)
        self.assertEqual([s['code'] for s in groups[0]['http_trajectory']],[403,302])

    def test_other_route_not_folded(self):
        e=engine([call(0,args=dict(command='curl https://example.test/a')),result(1),call(2,'b',args=dict(command='curl https://example.test/b')),result(3,'b')])
        self.assertEqual(len(project(e)),2)

    def test_edit_then_python_fold_not_mislabelled_verified(self):
        e=engine([call(0,name='edit',args=dict(path='D:\\Task\\work\\a.py')),result(1),call(2,'b',args=dict(command="cd 'D:\\Task'; python .\\work\\a.py")),result(3,'b')])
        g=project(e)
        self.assertEqual(len(g),1)
        self.assertEqual(g[0]['kind'],'workspace_iteration')
        packet,_=build_input(e,-1)
        self.assertEqual(packet['delta_blocks'][0]['goal_verification'],'unknown')

    def test_workspace_change_separates_scripts(self):
        e=engine([call(0,args=dict(command="cd 'D:\\A'; python work/a.py")),result(1),call(2,'b',args=dict(command="cd 'D:\\B'; python work/a.py")),result(3,'b')])
        self.assertEqual(len(project(e)),2)

    def test_hard_boundary_prevents_compression(self):
        e=engine([call(0,args=dict(command='curl https://example.test/a')),result(1),event(2,'human/intervention'),call(3,'b',args=dict(command='curl https://example.test/a')),result(4,'b')])
        self.assertEqual(len([g for g in project(e) if g['call_count']]),2)

    def test_compressed_aliases_cover_all_visible_events_once(self):
        e=engine([call(0),event(1,'step/end'),result(2),event(3,'turn/end')])
        ids=[i for g in project(e) for i in g['owned_event_ids']]
        canonical=[i for b in e.blocks if not b['hidden'] for i in b['owned_event_ids']]
        self.assertEqual(sorted(ids),sorted(canonical));self.assertEqual(len(set(ids)),len(ids))

    def test_compressed_sealed_prefix_never_changes(self):
        rows=[call(0,args=dict(command='curl https://example.test/a')),result(1),event(2,'assistant/message',content='continue'),call(3,'b',args=dict(command='curl https://example.test/a?page=2')),result(4,'b'),event(5,'human/intervention'),call(6,'c'),result(7,'c'),event(8,'turn/end')]
        e=Distiller();sealed={}
        for r in rows:
            e.ingest(envelope(r))
            for g in project(e):
                if g['id'] in sealed:self.assertEqual(sealed[g['id']],g)
                if g['state']=='sealed':sealed[g['id']]=copy.deepcopy(g)

    def test_ast_never_executes_payload(self):
        f=command_features('pwsh',dict(command="@'\nimport os\nos.system('DO_NOT_EXECUTE')\nopen('a.py').read()\n'@ | python -"))
        self.assertNotEqual(f['compression_role'],'inspect')


class TodoPrivacyTests(unittest.TestCase):
    def test_native_todo_tool_commit_on_success_only(self):
        rows=[call(0,name='todo/write',args=dict(todos=[dict(id='t1',content='inspect',status='in_progress')]))]
        e=engine(rows);self.assertIsNone(e.todos)
        e.ingest(envelope(result(1)))
        self.assertEqual(e.todos['items'][0]['content'],'inspect')
        self.assertEqual(project(e)[-1]['kind'],'plan_change')

    def test_failed_todo_not_committed(self):
        e=engine([call(0,name='todo/write',args=dict(todos=[dict(content='not accepted')])),result(1,error=True)])
        self.assertIsNone(e.todos)

    def test_hmac_before_packet_no_secret_in_cues_or_arguments(self):
        secret='SENTINEL_PRIVATE_123456'
        e=engine([event(0,'user/message',content='token='+secret),call(1,args=dict(command='curl https://example.test/a',headers=dict(Authorization='Bearer '+secret))),result(2,text='Authorization: Bearer '+secret)])
        p,_=build_input(e,-1);serialized=wire(p)
        self.assertNotIn(secret,serialized)
        self.assertIn('#',serialized)
        self.assertEqual(e.evidence['E0']['fields'][0]['excerpt']['spans'][0]['text'],'token='+secret)

    def test_shared_key_gives_same_redacted_packet(self):
        rows=[event(0,'user/message',content='password=known-private-value')]
        self.assertEqual(build_input(engine(rows))[0],build_input(engine(rows))[0])

    def test_url_credentials_are_redacted(self):
        e=engine([call(0,args=dict(command='wget https://user:pass@example.test/a')),result(1,text='https://user:pass@example.test/a')])
        p,_=build_input(e)
        self.assertNotIn('user:pass',wire(p))

    def test_known_secret_is_masked_before_excerpt_cut(self):
        secret='CREDENTIAL_SENTINEL_'+('PRIVATE_VALUE_'*70)
        e=engine([event(0,'user/message',content='prefix '+secret+' suffix'),call(1,args=dict(command='noop',token=secret)),result(2,text=secret)])
        p,_=build_input(e)
        self.assertNotIn('CREDENTIAL_SENTINEL_',wire(p))
        self.assertNotIn('PRIVATE_VALUE_',wire(p))

    def test_bare_known_secret_in_long_command_is_not_partly_leaked(self):
        secret='BARE_SECRET_'+('PRIVATE_VALUE_'*70)
        e=engine([call(0,args=dict(command='unknown_program '+secret,token=secret)),result(1,text='AssertionError: '+secret)])
        p,_=build_input(e)
        self.assertNotIn('BARE_SECRET_',wire(p))
        self.assertNotIn('PRIVATE_VALUE_',wire(p))

    def test_no_long_source_catalog_in_packet(self):
        e=engine([call(0,args=dict(command='x'*10000)),result(1,text='ok')])
        p,b=build_input(e)
        self.assertLess(b['background_bytes'],6144)
        self.assertTrue(all(set(r)=={'ref','observed_seq'} for r in p['carry']['evidence_catalog']))


class AutoBatchTests(unittest.TestCase):
    def test_split_preserves_contiguous_prefix_and_budget(self):
        b=PacketBatcher(max_bytes=6000,max_events=1000,redaction_key=b'x'*32);jobs=[]
        rows=[event(0,'user/message',content='goal')]
        for i in range(12):rows += [call(2*i+1,str(i),args=dict(command='curl https://example.test/a?page='+str(i))),result(2*i+2,str(i),'HTTP 403\n'+'noise '*100)]
        for r in rows:jobs+=b.ingest(envelope(r))
        jobs+=b.finish();self.assertGreater(len(jobs),2)
        after=-1
        for job in jobs:
            self.assertEqual(job['packet']['identity']['after_seq'],after)
            after=job['packet']['identity']['through_seq']
            self.assertLessEqual(job['budget']['input_bytes'],6000)
            self.assertTrue(all(r['observed_seq']<=after for r in job['packet']['carry']['evidence_catalog']))
        self.assertEqual(after,rows[-1]['seq'])

    def test_prior_packet_unchanged_after_future_secret_discovery(self):
        b=PacketBatcher(max_events=1,redaction_key=b'x'*32)
        old=b.ingest(envelope(event(0,'user/message',content='ordinary earlier text')))[0]
        saved=wire(old);b.ingest(envelope(event(1,'user/message',content='token=future-private-value')))
        self.assertEqual(wire(old),saved)

    def test_unfit_unit_does_not_silently_skip(self):
        b=PacketBatcher(max_bytes=1024)
        with self.assertRaisesRegex(ValueError,'indivisible'):b.ingest(envelope(event(0,'user/message',content='goal')))


if __name__=='__main__':unittest.main()
