import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from store import BridgeStore, atomic_write_json
from brancher import create_branch


class CheckpointFreezeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'main.txt').write_text('before', encoding='utf-8')
        self.store = BridgeStore(self.root / 'runtime')
        self.rt = self.store.tasks
        self.host = self.rt.register('freeze-chat', workspace_dir=str(self.ws))['host_key']
        self.tid = self.rt.create(self.host, 'title', 'frozen objective', 'create', 0)['task_id']
        h = self.rt.binding(self.host)['host']
        self.rt.acknowledge(self.host, h['binding_revision'], False, 'freeze-runtime')

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self):
        return self.store.planning.plan(self.tid, [dict(step_id='S1', title='original', done_when='tested')], 0)

    def report(self, cid):
        return self.store.frozen_checkpoint_context(self.tid, cid)

    def test_freeze_survives_future_parent_changes_and_branch_uses_it(self):
        task = self.rt.task(self.tid)
        task['contextual_input_refs'] = [{'seq': 1, 'text': 'original background'}]
        with self.rt.tx(): self.rt.put('tasks', self.tid, task)
        result = self.plan(); cid = result['checkpoint_id']
        before = self.report(cid)['context']
        self.store.planning.decide(self.tid, cid, 1, 'continue', 'decision', persistent=['future guidance'])
        task = self.rt.task(self.tid)
        task.update(objective='future objective', contextual_input_refs=[{'text': 'future'}])
        with self.rt.tx(): self.rt.put('tasks', self.tid, task)
        (self.ws / 'main.txt').write_text('after', encoding='utf-8')
        (self.ws / 'future.txt').write_text('not inherited', encoding='utf-8')
        self.store.planning.plan(self.tid, [dict(step_id='S1', title='future plan', done_when='new criteria')], 1)
        self.assertEqual(self.report(cid)['context'], before)
        self.assertEqual(before['workflow']['revision'], 1)
        self.assertEqual(before['workflow']['guidance'], [])
        self.assertEqual(before['workflow']['pending_card'], cid)
        branch = create_branch(self.store, self.tid, cid)
        child = self.rt.task(branch['session_id'])
        self.assertEqual(child['objective'], 'frozen objective')
        self.assertEqual(child['contextual_input_refs'], [{'seq': 1, 'text': 'original background'}])
        workspace = Path(branch['workspace_dir'])
        self.assertEqual((workspace / 'main.txt').read_text(), 'before')
        self.assertFalse((workspace / 'future.txt').exists())
        self.assertFalse(self.store.planning.get(child['task_id'])['guidance'])
        self.assertEqual((self.ws / 'main.txt').read_text(), 'after')

    def test_admitted_writer_rejects_freeze_then_retry_after_result(self):
        result = self.plan(); cid = result['checkpoint_id']
        self.store.planning.decide(self.tid, cid, 1, 'continue', 'decision')
        body = dict(external_session_id='freeze-chat', call_id='writer', tool_name='pwsh', tool_input={})
        self.assertTrue(self.rt.pre(body)['allow'])
        with self.assertRaisesRegex(ValueError, 'checkpoint_busy'):
            self.store.planning.checkpoint(self.tid, 1, [dict(step_id='S1', status='completed', summary='done')], title='progress', problem='p', plan='p')
        self.assertEqual(self.store.get_session(self.tid)['card_count'], 1)
        self.rt.post(dict(host_key=self.host, call_id='writer', tool_response={'exit_code': 0}))
        cid2 = self.store.planning.checkpoint(self.tid, 1, [dict(step_id='S1', status='completed', summary='done')], title='progress', problem='p', plan='p')
        report = self.report(cid2)
        self.assertTrue(report['standard_continuation_allowed'])
        self.assertEqual(report['context']['workflow']['batches'][-1]['checkpoint_id'], cid2)
        self.assertEqual(report['context']['workflow']['steps'][0]['status'], 'completed')

    def test_changed_capture_is_reported_and_branch_rejected(self):
        original = self.store._capture_workspace_pass
        count = [0]
        def capture(ws):
            value = original(ws)
            count[0] += 1
            if count[0] == 1: (self.ws / 'main.txt').write_text('changed')
            return value
        with patch.object(self.store, '_capture_workspace_pass', capture):
            result = self.plan()
        report = self.report(result['checkpoint_id'])
        self.assertIn('workspace_changed_or_unchecked', report['issues'])
        with self.assertRaisesRegex(ValueError, 'checkpoint_incomplete'):
            create_branch(self.store, self.tid, result['checkpoint_id'])

    def test_excluded_dependencies_are_distinct_from_missing_large_source(self):
        deps = self.ws / 'node_modules'; deps.mkdir(); (deps / 'a').write_text('dependency')
        m = self.store.capture_workspace_snapshot(self.ws)
        self.assertTrue(m['quality']['declared_scope_complete'])
        self.assertEqual(m['quality']['excluded'][0]['path'], 'node_modules')
        self.store.max_file_bytes = 2
        m = self.store.capture_workspace_snapshot(self.ws)
        self.assertFalse(m['quality']['declared_scope_complete'])
        self.assertTrue(any(x['reason'] == 'too_large' for x in m['quality']['issues']))

    def test_corrupt_or_missing_blob_blocks_standard_continuation(self):
        cid = self.plan()['checkpoint_id']
        m = self.store.get_snapshot_manifest(self.tid, cid)
        blob = self.store._blob_path(m['files']['main.txt']['sha256'])
        blob.write_bytes(b'corrupt')
        self.assertIn('blob_hash_mismatch:main.txt', self.report(cid)['issues'])
        blob.unlink()
        self.assertIn('blob_missing_or_invalid:main.txt', self.report(cid)['issues'])

    def test_legacy_no_fallback_and_manifest_event_tampering(self):
        cid = self.plan()['checkpoint_id']
        path = self.store._cards_dir(self.tid) / (cid + '.json')
        card = self.store.get_card(self.tid, cid)
        legacy = copy.deepcopy(card); legacy.pop('continuation_freeze')
        atomic_write_json(path, legacy)
        self.assertEqual(self.report(cid)['status'], 'legacy_incomplete')
        self.assertIsNone(self.report(cid)['context'])
        atomic_write_json(path, card)
        manifest_path = self.store._snapshots_dir(self.tid) / cid / 'manifest.json'
        manifest = json.loads(manifest_path.read_text()); manifest['file_count'] = 999
        atomic_write_json(manifest_path, manifest)
        self.assertIn('workspace_manifest_hash_mismatch', self.report(cid)['issues'])
        events = self.store._events_path(self.tid)
        lines = events.read_text(encoding='utf-8').splitlines()
        event = json.loads(lines[0]); event['payload']['tampered'] = True
        lines[0] = json.dumps(event)
        events.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        self.assertIn('event_prefix_hash_mismatch', self.report(cid)['issues'])

    def test_admission_is_serialized_during_capture(self):
        result = self.plan(); self.store.planning.decide(self.tid, result['checkpoint_id'], 1, 'continue', 'decision')
        entered, release, admitted = threading.Event(), threading.Event(), threading.Event()
        original = self.store.capture_workspace_snapshot
        def capture(ws):
            entered.set()
            if not release.wait(5): raise RuntimeError('capture timeout')
            return original(ws)
        errors = []
        def freeze():
            try:
                self.store.planning.checkpoint(self.tid, 1, [dict(step_id='S1', status='in_progress', summary='progress')], title='progress', problem='p', plan='p')
            except Exception as exc: errors.append(exc)
        def pre():
            self.rt.pre(dict(external_session_id='freeze-chat', call_id='next', tool_name='pwsh'))
            admitted.set()
        with patch.object(self.store, 'capture_workspace_snapshot', capture):
            worker = threading.Thread(target=freeze); worker.start()
            self.assertTrue(entered.wait(5))
            caller = threading.Thread(target=pre); caller.start()
            self.assertFalse(admitted.wait(.1))
            release.set(); worker.join(5); caller.join(5)
        self.assertFalse(errors)
        self.assertTrue(admitted.is_set())
        call = self.rt.row('calls', self.host + ':next')
        self.assertFalse(json.loads(call['data'])['pre']['allow'])

    def test_existing_guidance_and_consumption_are_frozen(self):
        p = self.plan()
        self.store.planning.decide(self.tid, p['checkpoint_id'], 1, 'continue', 'approve',
                                   one_shot='once', persistent=['keep interface'])
        cid = self.store.planning.checkpoint(self.tid, 1,
            [dict(step_id='S1', status='in_progress', summary='progress')], title='progress', problem='p', plan='p')
        frozen = self.report(cid)['context']
        self.assertEqual([g['text'] for g in frozen['workflow']['guidance']], ['once', 'keep interface'])
        self.assertFalse(frozen['workflow']['guidance'][0]['acknowledged'])
        self.store.planning.decide(self.tid, cid, 1, 'continue', 'approve2',
                                   revoke=[frozen['workflow']['guidance'][1]['id']])
        self.assertTrue(self.report(cid)['context']['workflow']['guidance'][1]['active'])
        child = create_branch(self.store, self.tid, cid)
        guidance = self.store.planning.context(child['session_id'])['guidance']
        self.assertEqual([g['text'] for g in guidance], ['keep interface'])

    def test_unavailable_workspace_and_unfinalized_freeze_not_ready(self):
        m = self.store.capture_workspace_snapshot(self.root / 'absent')
        self.assertFalse(m['quality']['capture_available'])
        self.assertFalse(m['quality']['declared_scope_complete'])
        cid = self.plan()['checkpoint_id']
        card = self.store.get_card(self.tid, cid); card['freeze_finalized'] = False
        atomic_write_json(self.store._cards_dir(self.tid) / (cid + '.json'), card)
        self.assertIn('freeze_not_finalized', self.report(cid)['issues'])

    def test_read_failure_is_incomplete_not_an_empty_success(self):
        original = __import__('os').open
        def broken(path, *args, **kwargs):
            if str(path).endswith('main.txt'): raise PermissionError(13, 'test denied', str(path))
            return original(path, *args, **kwargs)
        with patch('os.open', broken):
            m = self.store.capture_workspace_snapshot(self.ws)
        self.assertTrue(m['available'])
        self.assertFalse(m['quality']['declared_scope_complete'])
        self.assertEqual(m['quality']['issues'][0]['reason'], 'read_error:13')

    def test_restart_reads_same_frozen_input(self):
        cid = self.plan()['checkpoint_id']
        before = self.report(cid)
        restarted = BridgeStore(self.root / 'runtime')
        self.assertEqual(restarted.frozen_checkpoint_context(self.tid, cid), before)

    def test_unreadable_manifest_reports_missing_evidence(self):
        cid = self.plan()['checkpoint_id']
        manifest = self.store._snapshots_dir(self.tid) / cid / 'manifest.json'
        manifest.write_text('{broken', encoding='utf-8')
        report = self.report(cid)
        self.assertFalse(report['standard_continuation_allowed'])
        self.assertIn('unreadable_workspace_manifest', report['issues'])


if __name__ == '__main__': unittest.main()
