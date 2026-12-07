import tempfile
from pathlib import Path
from store import BridgeStore


class Fixture:
    def __init__(self):
        self.tmp=tempfile.TemporaryDirectory();self.ws=Path(self.tmp.name)/'ws';self.ws.mkdir()
        (self.ws/'a.py').write_text('x=1\n');(self.ws/'tests').mkdir()
        (self.ws/'tests/test_a.py').write_text('import unittest\nclass T(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n')
        self.store=BridgeStore(Path(self.tmp.name)/'runtime');self.rt=self.store.tasks;self.n=0
        self.host=self.rt.register('step35-fixture',workspace_dir=str(self.ws))['host_key']
        self.tid=self.rt.create(self.host,'test','test objective','create',0)['task_id']
        self.ack()
        self.approve()
    def close(self):self.tmp.cleanup()
    def ack(self):
        h=self.rt.data('hosts',self.host)
        self.rt.acknowledge(self.host,h['binding_revision'],False,'fixture')
    def approve(self):
        w=self.store.planning.get(self.tid)
        p=self.store.planning.plan(self.tid,[dict(step_id='S1',title='test',done_when='observed')],w['revision'])
        self.store.planning.decide(self.tid,p['checkpoint_id'],p['workflow']['revision'],'continue','approve-'+str(w['revision']))
    def body(self,**kw):
        self.n+=1;s=self.rt.controls.state(self.tid)
        return dict(request_id='s35-'+str(self.n),**{k:s[k] for k in ('run_id','epoch','binding_revision')},**kw)
    def item(self,kind='advisory',**kw):
        return dict(criterion_id='c1',text='保留兼容性',kind=kind,scope=['a.py'],check={'recipe_id':'unittest_summary_v1'} if kind=='evidence_check' else {'kind':'protected_paths'} if kind=='deterministic_gate' else {},**kw)
    def confirm(self,items,objective=None):
        c=self.rt.contracts.current(self.tid)
        d=self.rt.contracts.mutate(self.tid,'drafts',self.body(expected_contract_version=c['version'],items=items,objective=objective or c['objective']))['draft']
        return self.rt.contracts.mutate(self.tid,'confirm',self.body(expected_contract_version=c['version'],draft_id=d['draft_id'],expected_diff_hash=d['diff_hash']))
    def pre(self,call='verify',name='pwsh',args=None):
        return self.rt.pre(dict(external_session_id='step35-fixture',workspace_dir=str(self.ws),call_id=call,tool_name=name,tool_input=args if args is not None else {'command':'python -m unittest discover -s tests -v'}))
    def post(self,call='verify',response=None):
        return self.rt.post(dict(host_key=self.host,call_id=call,tool_response=response or {'exit_code':0,'output':'Ran 1 test in 0.001s\n\nOK\n'}))
