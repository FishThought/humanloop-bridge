"""Recorded facts and snapshots only. No translator client, model mock or tool execution."""
import copy,tempfile,threading
from pathlib import Path
from types import SimpleNamespace
from translator.snapshots import SnapshotStore
from translator.prefix import PrefixSource
from translator.read_models import ReaderServices


class LocalReader:
    def __init__(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=SnapshotStore(Path(self.tmp.name)/'snapshots.sqlite3')
        rows=[dict(schema='humanloop.raw-event/v1',dataset_id='step4-fixture',session_id='recorded',native_seq=i,
                   source_ref={'sha256':'recorded','offset':i,'length':1},payload=dict(seq=i,time=i,type='model_text',data={'text':'记录中的表达，不调用模型'}),replay={'generation':0}) for i in range(13)]
        self.source=PrefixSource(rows);self.values=[]
        for version,seq in ((1,5),(2,12)):
            nodes=[dict(id='P1',kind='phase',parent_id=None,title='核对实现',outcome_line='过程记录',status='active',refs=['E1:0']),
                   dict(id='A1',kind='attempt',parent_id='P1',title='检查第一条路线',outcome_line='观察到403，具体原因未证',status='switched',refs=['E2:0']),
                   dict(id='A2',kind='attempt',parent_id='P1',title='检查另一条路线',outcome_line='尚待核验',status='active',refs=['E4:0']),
                   dict(id='C1',kind='cluster',parent_id='A2',title='核对证据',outcome_line='只读记录',status='in_progress',refs=['E4:0'])]
            tree=dict(dataset_id='step4-fixture',version=version,through_seq=seq,nodes=nodes,transitions=[dict(from_id='A1',to_id='A2',reason='第一条路线受阻，另查已有线索',reason_basis='model_self_report',refs=['E4:0'])],active_path=['P1','A2','C1'],now_caption='核对记录')
            body=dict(identity=dict(dataset_id='step4-fixture',tree_run_id='recorded-run',route_id='route',replay_generation=0,source_epoch=0,tree_version=version,semantic_seq=seq),
                      tree=tree,memory={},contract=None,task={},provenance='recorded_tree_replay',alignment_check=None)
            meta=self.store.append(body);self.values.append(self.store.get(meta['snapshot_id']))
        last=self.values[-1];i=last['identity']
        self.run=SimpleNamespace(snapshot_store=self.store,source=self.source,tree_run_id=i['tree_run_id'],records=[],read_only=True,reader_warnings=[],usage_persistence_failures=0)
        self.run.scheduler=SimpleNamespace(lock=threading.RLock(),tree=last['tree'],semantic_committed_seq=12,static_visible_seq=12,raw_seen_seq=12,pending_events=0,replay_generation=0,source_epoch=0,route_binding_id='route',state='paused')
        self.run.ensure_snapshot=lambda:self.store.metadata(last)
        self.run.read_models=ReaderServices(self.run)
        for snapshot in self.values:self.run.read_models.on_snapshot(snapshot['snapshot_id'])
    def facts(self,index=-1):return self.run.read_models.on_snapshot(self.values[index]['snapshot_id'])
    def close(self):self.store.close();self.tmp.cleanup()


def close_task(f,action='finish'):
    c=f.rt.controls.state(f.tid);run=c['run_id']
    f.rt.action(f.tid,action,'step4-close-'+action,c['binding_revision'],run);f.ack()
    return run


def report_for(f,reader):
    f.confirm([f.item('evidence_check')])
    f.rt.verification.prepare(f.tid,f.body(expected_contract_version=1,criterion_id='c1',recipe_id='unittest_summary_v1'))
    assert f.pre()['allow'];f.post()
    rid=close_task(f);report=f.rt.frozen_verification.report(rid)
    origin=report['origin'];snapshot=reader.values[-1]
    required={report['captured_bridge_seq']}
    for r in report['receipts']:required.update(r[k] for k in ('result_seq','captured_seq'))
    mapping={str(k):8+i for i,k in enumerate(sorted(required))}
    source=dict(native_binding=origin,scope_id=snapshot['scope_id'])
    return f.rt.frozen_verification.bind('source',source,snapshot,rid,mapping)
