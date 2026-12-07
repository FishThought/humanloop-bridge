import copy
import unittest
from concurrent.futures import ThreadPoolExecutor
from tests.step35_fixture import Fixture


class ContractsTests(unittest.TestCase):
    def setUp(self):self.f=Fixture();self.rt=self.f.rt
    def tearDown(self):self.f.close()
    def test_review_only_keeps_approval_and_queued_target(self):
        f=self.f
        with self.rt.tx():d=self.rt.queue_delivery(self.rt.data('hosts',f.host),self.rt.task(f.tid),'original',request_id='target')
        before=f.store.planning.get(f.tid)['approved_revision']
        r=f.confirm([f.item()]);self.assertFalse(r['requires_plan_review'])
        self.assertEqual(f.store.planning.get(f.tid)['approved_revision'],before)
        self.assertEqual(r['contract']['gate_revision'],0)
        f.ack();self.assertEqual(self.rt.delivery(f.host,'fixture')['delivery']['delivery_id'],d['delivery_id'])
    def test_gate_requires_pause_and_new_plan(self):
        f=self.f
        with self.assertRaisesRegex(ValueError,'pause_before'):f.confirm([f.item('deterministic_gate')])
        self.rt.controls.apply(f.tid,f.body(action='pause'))
        r=f.confirm([f.item('deterministic_gate')]);self.assertTrue(r['requires_plan_review'])
        with self.assertRaisesRegex(ValueError,'new_plan_approval'):
            self.rt.controls.apply(f.tid,f.body(action='continue',review_contract_version=1))
        f.approve();self.rt.controls.apply(f.tid,f.body(action='continue',review_contract_version=1))
        self.assertFalse(f.pre('write','write',{'path':'a.py'})['allow'])
    def test_draft_not_effective_idempotent_conflict(self):
        f=self.f;b=f.body(expected_contract_version=0,items=[f.item()])
        a=self.rt.contracts.mutate(f.tid,'drafts',b)
        self.assertEqual(a,self.rt.contracts.mutate(f.tid,'drafts',b));self.assertEqual(self.rt.contracts.current(f.tid)['version'],0)
        b['items']=[]
        with self.assertRaisesRegex(ValueError,'different intent'):self.rt.contracts.mutate(f.tid,'drafts',b)
    def test_unknown_gate_scope_and_client_authority_rejected(self):
        f=self.f
        for item in [dict(f.item('deterministic_gate'),check={'kind':'concurrency'}),dict(f.item(),scope=['../secret']),dict(f.item(),enforcement_support='verified')]:
            with self.assertRaises(ValueError):f.confirm([item])
    def test_cosmetic_reasons_keep_definition(self):
        f=self.f;a=f.confirm([f.item(reason='one')])['contract'];b=f.confirm([f.item(reason='two')])['contract']
        self.assertEqual(a['items'][0]['definition_hash'],b['items'][0]['definition_hash'])
        self.assertEqual(a['gate_revision'],b['gate_revision'])
    def test_revoke_keeps_immutable_history(self):
        f=self.f;f.confirm([f.item()])
        r=self.rt.contracts.mutate(f.tid,'revoke',f.body(expected_contract_version=1,item_ids=['c1']))
        self.assertEqual(r['contract']['items'],[])
        self.assertEqual(len(self.rt.contracts.get(f.tid)['versions']),2)
    def test_two_confirmers_one_winner(self):
        f=self.f;d=self.rt.contracts.mutate(f.tid,'drafts',f.body(expected_contract_version=0,items=[f.item()]))['draft']
        bodies=[f.body(expected_contract_version=0,draft_id=d['draft_id'],expected_diff_hash=d['diff_hash']) for _ in range(2)]
        def run(b):
            try:self.rt.contracts.mutate(f.tid,'confirm',b);return 1
            except ValueError:return 0
        with ThreadPoolExecutor(max_workers=2) as pool:self.assertEqual(sum(pool.map(run,bodies)),1)
    def test_review_does_not_trigger_pause_drift(self):
        f=self.f;self.rt.controls.apply(f.tid,f.body(action='pause'));f.confirm([f.item()])
        self.rt.controls.apply(f.tid,f.body(action='continue'))
        self.assertEqual(self.rt.controls.state(f.tid)['gate'],'running')

if __name__=='__main__':unittest.main()
