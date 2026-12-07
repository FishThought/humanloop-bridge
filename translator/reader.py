# coding: utf-8
"""Version-consistent reader endpoints, deliberately separate from tool control."""
import copy
import json
import re
from pathlib import Path
from urllib.parse import parse_qs,urlparse
from distiller.packet import _refs
from distiller.signals import wire
from .projector import project_subtree
from .snapshots import SnapshotError

ROOT=Path(__file__).resolve().parents[1]
ASSETS={
 'base.css':ROOT/'static/style.css',
 'next.css':ROOT/'static/next/style.css',
 'reader.css':ROOT/'translator/reader.css',
 'trace-canvas.js':ROOT/'static/next/vendor/trace-canvas.js',
 'card-canvas.js':ROOT/'static/next/vendor/card-canvas.js',
 'node-renderer.js':ROOT/'static/next/node-renderer.js',
 'canvas-pane-layout.js':ROOT/'static/next/canvas-pane-layout.js',
 'reader.js':ROOT/'translator/reader_app.js',
 'explanation.js':ROOT/'translator/reader_explainer.js',
 'study.js':ROOT/'translator/reader_study.js',
 'step4.js':ROOT/'translator/reader_step4.js',
}


def page():return (ROOT/'translator/reader.html').read_text(encoding='utf-8')


class ReaderAPI:
    def __init__(self,run):self.run=run

    def _capture(self):
        r=self.run;s=r.scheduler
        with s.lock:
            latest=copy.deepcopy(r.ensure_snapshot())
            return (latest,r.snapshot_store,latest['scope_id'],s.semantic_committed_seq,
                dict(state=s.state,raw_seen_seq=s.raw_seen_seq,static_visible_seq=s.static_visible_seq,
                     pending_events=s.pending_events,replay_generation=s.replay_generation,active_path=list(s.tree.get('active_path',[]))),
                tuple(r.records))

    def _fence(self,scope):
        s=self.run.scheduler
        with s.lock:
            from .snapshots import SnapshotStore
            identity=dict(dataset_id=s.tree['dataset_id'],tree_run_id=self.run.tree_run_id,
                route_id=s.route_binding_id,replay_generation=s.replay_generation,source_epoch=s.source_epoch)
            if SnapshotStore.scope(identity)!=scope:raise SnapshotError('snapshot_scope_changed')

    def get(self,path):
        scope=self._capture()[2]
        result=self._get(path)
        self._fence(scope)
        return result


    def _get(self,path):
        parsed=urlparse(path);q=parse_qs(parsed.query);name=parsed.path
        def arg(k,default=None):
            values=q.get(k,[default])
            if len(values)!=1:raise ValueError('duplicate_query_parameter')
            return values[0]
        def number(k,default,maximum):
            value=int(arg(k,str(default)))
            if not 0<=value<=maximum:raise ValueError('query_limit')
            return value
        r=self.run;s=r.scheduler
        latest,store,scope,cut,captured,records=self._capture()
        def snapshot(ident=None):
            value=store.get(ident or arg('id',latest['snapshot_id']),scope)
            if value['identity']['semantic_seq']>cut:raise SnapshotError('snapshot_not_in_observed_prefix')
            return value
        if name=='/api/reader/state':
            current=snapshot(latest['snapshot_id']);a=current.get('alignment_check')
            # This lane is live even while an individual client reads history.
            latest_risk=a if a and (a.get('verdict') in ('drifting','blocked','unverified_claim') or any(f.get('kind') in ('boundary_violation','unverified_finish','repeated_stuck') for f in a.get('findings',[]))) else None
            risk_after=number('risk_after',0,2**62) if arg('risk_scope')==scope else 0
            from build_identity import loaded_identity
            return dict(build=getattr(r,'reader_build',None) or loaded_identity(),latest=latest,state=captured['state'],raw_seen_seq=captured['raw_seen_seq'],static_visible_seq=captured['static_visible_seq'],
                semantic_committed_seq=cut,pending_events=captured['pending_events'],replay_generation=captured['replay_generation'],
                read_only=r.read_only,latest_risk=latest_risk,risk_feed=store.risks(scope,risk_after),active_path=captured['active_path'],error=getattr(r,'reader_error',None),
                raw_evidence_available=r.source.first<=r.source.last,
                translation_controls='shared_observer_only_not_work_agent',batch_policy='unchanged_step1_single_flight',
                retention='append_only_no_silent_eviction',reader_warnings=r.reader_warnings)
        if name=='/api/reader/snapshots':
            before=number('before',2**62,2**62)
            return store.list(scope,before,number('limit',40,100))
        if name=='/api/reader/diff':
            old=snapshot(arg('from'));new=snapshot(arg('to'))
            return store.diff(old['snapshot_id'],new['snapshot_id'],scope)
        value=snapshot()
        services=r.read_models
        if name=='/api/reader/step4/view':return services.step4(value)
        if name=='/api/reader/dashboard':return services.dashboard(value)
        if name=='/api/reader/usage':return dict(snapshot_id=value['snapshot_id'],historical=services.usage.summary(r.tree_run_id,value['identity']['semantic_seq']),current=services.usage.summary(r.tree_run_id),persistence_failures=r.usage_persistence_failures)
        if name=='/api/reader/search':
            services.on_snapshot(value['snapshot_id'])
            return services.search.query(value,arg('q',''),number('limit',30,100))
        if name=='/api/reader/anchors':return dict(snapshot_id=value['snapshot_id'],items=services.anchors.list(scope,value['ordinal']))
        if name=='/api/reader/anchor':
            anchor=services.anchors.get(arg('anchor',''),scope)
            if anchor['snapshot_seq']>value['identity']['semantic_seq']:raise SnapshotError('snapshot_not_in_observed_prefix')
            return dict(anchor=anchor,successors=services.anchors.successors(anchor,value))
        if name=='/api/reader/brief':
            anchor=services.anchors.get(arg('anchor',''),scope)
            original=snapshot(anchor['snapshot_id'])
            if anchor['snapshot_seq']>value['identity']['semantic_seq']:raise SnapshotError('snapshot_not_in_observed_prefix')
            post=value if arg('include_postscript','false')=='true' and value['identity']['semantic_seq']>anchor['snapshot_seq'] else None
            return services.brief(anchor,original,postscript=post)
        if name=='/api/reader/metrics':return services.metrics(value,records)
        if name=='/api/reader/badges':
            from .dashboard import folded_changes
            old=snapshot(arg('from'));ids=arg('visible','').split(',')
            if len(ids)>9:raise ValueError('badge_card_limit')
            return folded_changes(old,value,ids,store.diff(old['snapshot_id'],value['snapshot_id'],scope))
        if name=='/api/reader/snapshot':
            try:result=project_subtree(value,arg('focus'),number('offset',0,10**7),number('limit',9,9))
            except ValueError as e:
                if str(e)=='focus_not_in_snapshot':raise SnapshotError('focus_not_in_snapshot')
                raise
            result['metadata']=store.metadata(value)
            result['storyline']=services.storyline(value)
            return result
        if name=='/api/reader/tree':
            offset=number('offset',0,10**7);limit=number('limit',100,200)
            if not limit:raise ValueError('query_limit')
            t=copy.deepcopy(value['tree']);nodes=t.pop('nodes')
            return dict(snapshot=store.metadata(value),tree=t,nodes=nodes[offset:offset+limit],total=len(nodes),
                        next_offset=offset+limit if offset+limit<len(nodes) else None)
        if name=='/api/reader/evidence':
            ref=arg('ref','');match=re.fullmatch(r'E(\d+):\d+',ref)
            if not match:raise ValueError('invalid_ref')
            seq=int(match[1])
            if seq>value['identity']['semantic_seq']:raise SnapshotError('evidence_not_in_displayed_snapshot')
            if ref not in _refs(value) and ref not in _refs(services.on_snapshot(value['snapshot_id'])):raise SnapshotError('evidence_not_referenced_by_snapshot')
            if not r.source.first<=seq<=r.source.last:raise SnapshotError('evidence_source_unavailable')
            offset=number('offset',0,10**8);limit=number('limit',12000,32000)
            if limit<1:raise ValueError('query_limit')
            text=wire(r.source.rows[seq-r.source.first])
            from .glossary import evidence_guide
            return dict(snapshot_id=value['snapshot_id'],ref=ref,seq=seq,privacy='private_original_raw_not_redacted',guide=evidence_guide(r.source.rows[seq-r.source.first]),
                        raw_json_chunk=text[offset:offset+limit],offset=offset,total_characters=len(text),
                        next_offset=offset+limit if offset+limit<len(text) else None)
        raise SnapshotError('reader_endpoint_not_found')
    def _post(self,path,body):
        if not isinstance(body,dict):raise ValueError('invalid_reader_body')
        r=self.run;s=r.scheduler
        latest,store,scope,cut,captured,records=self._capture()
        value=store.get(body.get('snapshot_id',''),scope)
        if value['identity']['semantic_seq']>cut:raise SnapshotError('snapshot_not_in_observed_prefix')
        if path=='/api/reader/anchors':
            if set(body)!={'snapshot_id','node_id'}:raise ValueError('invalid_anchor_fields')
            return r.read_models.anchors.create(value,body['node_id'])
        if path=='/api/reader/brief':
            if set(body)-{'snapshot_id','anchor_id','guidance','include_postscript'} or not {'snapshot_id','anchor_id'}<=set(body):raise ValueError('invalid_brief_fields')
            anchor=r.read_models.anchors.get(body['anchor_id'],latest['scope_id'])
            if anchor['snapshot_seq']>value['identity']['semantic_seq']:raise SnapshotError('snapshot_not_in_observed_prefix')
            original=r.snapshot_store.get(anchor['snapshot_id'],latest['scope_id'])
            post=value if body.get('include_postscript') is True and value['identity']['semantic_seq']>anchor['snapshot_seq'] else None
            return r.read_models.brief(anchor,original,body.get('guidance',''),post)
        raise SnapshotError('reader_endpoint_not_found')

    def post(self,path,body):
        scope=self._capture()[2]
        result=self._post(path,body)
        self._fence(scope)
        return result
