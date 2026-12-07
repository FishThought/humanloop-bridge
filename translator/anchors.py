# coding: utf-8
"""Immutable context-only bookmarks; successors are a separate as-of projection."""
import json
import uuid
from distiller.signals import wire
from .snapshots import SnapshotError


class AnchorStore:
    def __init__(self,store):
        self.store=store
        with store.lock,store.db:store.db.execute('CREATE TABLE IF NOT EXISTS reader_anchors (id TEXT PRIMARY KEY, scope TEXT NOT NULL, snapshot_id TEXT NOT NULL, ordinal INTEGER NOT NULL, body TEXT NOT NULL)')

    def create(self,snapshot,node_id):
        node=next((n for n in snapshot['tree']['nodes'] if n['id']==node_id),None)
        if node is None or node_id.startswith('view:'):raise SnapshotError('anchor_requires_global_semantic_node')
        contract=snapshot.get('contract') or {}
        value=dict(anchor_id='anc_'+uuid.uuid4().hex,snapshot_id=snapshot['snapshot_id'],scope_id=snapshot['scope_id'],
                    identity=snapshot['identity'],node_id=node_id,tree_version=snapshot['identity']['tree_version'],
                    snapshot_seq=snapshot['identity']['semantic_seq'],evidence_refs=node.get('refs',[]),
                    contract_version=contract.get('version'),restore_level='L1_context_only',title=node['title'])
        with self.store.lock,self.store.db:self.store.db.execute('INSERT INTO reader_anchors VALUES (?,?,?,?,?)',(value['anchor_id'],snapshot['scope_id'],snapshot['snapshot_id'],snapshot['ordinal'],wire(value)))
        return value

    def get(self,ident,scope):
        with self.store.lock:row=self.store.db.execute('SELECT body FROM reader_anchors WHERE id=? AND scope=?',(ident,scope)).fetchone()
        if row is None:raise SnapshotError('anchor_not_found')
        return json.loads(row[0])

    def list(self,scope,ordinal):
        with self.store.lock:rows=self.store.db.execute('SELECT body FROM reader_anchors WHERE scope=? AND ordinal<=? ORDER BY rowid DESC LIMIT 100',(scope,ordinal)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def successors(self,anchor,snapshot):
        if anchor['scope_id']!=snapshot['scope_id'] or anchor['snapshot_seq']>snapshot['identity']['semantic_seq']:raise SnapshotError('anchor_as_of_scope_mismatch')
        nodes={n['id']:n for n in snapshot['tree']['nodes']};node=nodes.get(anchor['node_id'])
        start=node.get('parent_id') if node and node['kind']=='cluster' else anchor['node_id']
        result=[];seen={start};queue=[start]
        while queue:
            parent=queue.pop(0)
            for edge in snapshot['tree'].get('transitions',[]):
                if edge['from_id']==parent and edge['to_id'] not in seen:
                    seen.add(edge['to_id']);queue.append(edge['to_id']);result.append(edge)
        return dict(as_of_snapshot_id=snapshot['snapshot_id'],transitions=result,anchor_unchanged=True)
