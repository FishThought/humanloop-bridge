import copy
from tests.step4_fixture import LocalReader,report_for
from translator.snapshots import SnapshotStore
from translator.read_models import ReaderServices


class StudyReader(LocalReader):
    def __init__(self):
        super().__init__();old=copy.deepcopy(self.values[-1]);self.store.close()
        # Separate DB, chronologically appended frames; no reconstruction from a future tree.
        self.store=SnapshotStore(__import__('pathlib').Path(self.tmp.name)/'study.sqlite3');self.run.snapshot_store=self.store;self.values=[]
        for version,seq in ((0,3),(1,5),(2,12)):
            snap=copy.deepcopy(old);snap.pop('snapshot_id',None);snap.pop('scope_id',None)
            snap['identity'].update(tree_version=version,semantic_seq=seq)
            snap['tree'].update(version=version,through_seq=seq)
            if seq==3:
                snap['tree']['nodes']=[n for n in snap['tree']['nodes'] if n['id'] in ('P1','A1')]
                snap['tree']['nodes'][1].update(status='active',title='BEFORE_ONLY_先核对现有线索',outcome_line='尚无换路结果')
                snap['tree'].update(transitions=[],active_path=['P1','A1'],now_caption='BEFORE_ONLY')
            else:
                snap['tree']['nodes'][2].update(title='AFTER_SECRET_改查另一条路线')
                snap['tree']['transitions'][0]['reason']='AFTER_SECRET_原路线受阻，核对其他线索'
            meta=self.store.append(snap);self.values.append(self.store.get(meta['snapshot_id']))
        self.run.read_models=ReaderServices(self.run)
        for snap in self.values:self.run.read_models.on_snapshot(snap['snapshot_id'])
