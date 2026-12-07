# coding: utf-8
"""Open previously accepted trace snapshots without any host/model connection."""
import hashlib
import json
from pathlib import Path
from dsh_replay.store import Tape
from distiller.signals import digest,wire
from .packet import empty_tree
from .prefix import PrefixSource
from .runner import TranslationRun
from .reducer import reduce_tree
from .snapshots import SnapshotStore,snapshot_body


class NoModelClient:
    def invoke(self,*args,**kwargs):raise RuntimeError('recorded_reader_never_dispatches_models')
    def cancel(self,*args,**kwargs):return dict(cancel_requested=False,reason='recorded_reader')


def open_recorded(tape_path,trace_path,output):
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=True)
    (output/'.gitignore').write_text('*\n',encoding='utf-8')
    raw=Path(trace_path).read_bytes();trace_sha=hashlib.sha256(raw).hexdigest()
    records=[json.loads(line) for line in raw.decode('utf-8').splitlines() if line.strip()]
    committed=[r for r in records if r.get('status')=='committed']
    if not committed:raise ValueError('trace_has_no_accepted_semantic_snapshots')
    if committed[0]['packet']['identity']['base_tree_version']!=0 or any(r.get('replay_generation',0)!=0 for r in committed):raise ValueError('reader_import_requires_one_contiguous_generation_from_tree_version_zero')
    first=committed[0]['packet']['identity']['after_seq']+1
    seen=max(r['packet']['identity']['through_seq'] for r in records if 'packet' in r)
    with Tape(tape_path) as tape:
        dataset=tape.manifest['dataset_id']
        if not tape.first<=first<=seen<=tape.last:raise ValueError('recorded_trace_outside_tape')
        if any(r['packet']['identity']['dataset_id']!=dataset for r in committed):raise ValueError('recorded_dataset_mismatch')
        source=PrefixSource([tape.envelope(i) for i in range(tape.first,seen+1)])
        source_sha=tape.manifest['decoded_sha256']
    manifest=output/'reader-source.json'
    provenance=dict(schema='humanloop.recorded-reader/v1',source_sha256=source_sha,trace_sha256=trace_sha,
                    first_seq=first,last_observed_seq=seen,through_seq=committed[-1]['tree']['through_seq'],
                    accepted_snapshots=len(committed),native_model_calls=0,quality_acceptance='not_performed',full_turn_acceptance='not_inferred_from_import')
    if manifest.exists():
        old=json.loads(manifest.read_text(encoding='utf-8'))
        if any(old[k]!=provenance[k] for k in ('source_sha256','trace_sha256')):raise ValueError('reader_output_bound_to_other_source')
    run=TranslationRun(source,NoModelClient(),dict(provider='recorded',model='accepted-trace'),first=first,last=seen,
                       contract=committed[0]['packet'].get('task',{}).get('contract'),protocol='declarative')
    run.read_only=True;run.tree_run_id='recorded-'+digest(dict(source=source_sha,trace=trace_sha))
    store=SnapshotStore(output/'snapshots.sqlite3');run.enable_snapshots(store)
    s=run.scheduler;tree=empty_tree(dataset,first-1);memory={}
    for r in committed:
        # This rebuilds the memory from already accepted patches, not a new
        # translation or a claim about historical semantic quality.
        tree,memory,_=reduce_tree(tree,memory,r['packet'],r['proposal'])
        if tree!=r['tree']:raise ValueError('accepted_trace_tree_integrity_mismatch')
        s.replay_generation=r.get('replay_generation',0)
        meta=store.append(snapshot_body(run,tree,memory,r,provenance='previously_accepted_trace_not_new_model_output'))
        s.tree=tree;s.memory=memory;s.semantic_committed_seq=tree['through_seq'];s.history[s.semantic_committed_seq]=(tree,memory)
        run.latest_snapshot=meta
        run.update_read_models(meta)
    run.records=records;s.state='recorded_only'
    for record in records:
        try:run.read_models.usage.record(run,record)
        except Exception as e:
            run.usage_persistence_failures+=1;run.reader_warnings=(run.reader_warnings+['usage_import:'+type(e).__name__])[-10:]
    run._snapshot_cursor=(s.replay_generation,s.source_epoch,s.route_binding_id,tree['version'],s.semantic_committed_seq)
    manifest.write_text(wire(provenance)+'\n',encoding='utf-8')
    return run
