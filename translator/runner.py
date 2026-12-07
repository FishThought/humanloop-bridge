"""Native-only experiment orchestration. Fixtures cannot produce real metrics."""
import copy
import json
import time
import uuid
from pathlib import Path
from dsh_replay.store import Tape
from distiller.signals import wire,digest
from distiller.privacy import discover,redact_export
from .prefix import PrefixSource
from .packet import empty_tree
from .scheduler import Scheduler,job_id
from .prompt import REVISION,prompt_hash
from .reducer import reduce_tree
from .sentinel import Sentinel
from .review import write_review
from .stability import boundaries,jitter_metrics
from .protocol import template
from .compiler import binding,compile_ir,CompileError,OpBudgetExceeded,smaller_prefix
from .alignment import assessment_counts
from .schema import validate
from .snapshots import snapshot_body,SnapshotError


def save(path,value):Path(path).write_text(wire(value)+'\n',encoding='utf-8')


def code_hash():
    import hashlib
    root=Path(__file__).parents[1]
    return digest({p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for directory in ('translator','distiller','lib') for p in (root/directory).rglob('*') if p.is_file() and '__pycache__' not in p.parts})


class TranslationRun:
    def __init__(self,source,client,selection,*,first,last,contract=None,mode='lowest_supported',candidate_cuts=None,unit_fixture=False,protocol='imperative',few_shot=False):
        self.source=source;self.client=client;self.selection=selection;self.contract=contract;self.mode=mode;self.last=last
        self.protocol=protocol;self.template=template(protocol,few_shot);self.prefix_caps={}
        self.scheduler=Scheduler(empty_tree(source.rows[0]['dataset_id'],first-1),route_binding_id=digest(dict(selection=selection,mode=mode,protocol=protocol,prompt_sha=self.template['sha256'])))
        self.scheduler.observe(last,last);self.sentinel=Sentinel();self.records=[];self.current_job=None;self.sensitivity='quiet_guard'
        self.candidate_cuts=candidate_cuts or [last]
        self.unit_fixture=unit_fixture
        self.attempt_indices={}
        self.repair_feedback={}
        self.tree_run_id=uuid.uuid4().hex;self.snapshot_store=None;self.latest_snapshot=None;self.read_only=False
        self.read_models=None;self.reader_warnings=[];self.usage_persistence_failures=0
        self.preview_sentinels={mode:Sentinel() for mode in ('quiet_guard','proactive_patrol')}

    def enable_snapshots(self,store):
        with self.scheduler.lock:
            if self.snapshot_store is not None and self.snapshot_store is not store:raise SnapshotError('snapshot_store_already_bound')
            self.snapshot_store=store
            meta=self.ensure_snapshot()
            if self.read_models is None:
                from .read_models import ReaderServices
                self.read_models=ReaderServices(self)
            self.update_read_models(meta)
            return meta

    def update_read_models(self,meta=None):
        if self.read_models is None:return
        try:self.read_models.on_snapshot((meta or self.latest_snapshot)['snapshot_id'])
        except Exception as e:self.reader_warnings=(self.reader_warnings+[type(e).__name__+':'+str(e)[:160]])[-10:]

    def ensure_snapshot(self):
        s=self.scheduler
        with s.lock:
            if self.snapshot_store is None:raise SnapshotError('snapshot_store_not_bound')
            identity=(s.replay_generation,s.source_epoch,s.route_binding_id,s.tree['version'],s.semantic_committed_seq)
            if getattr(self,'_snapshot_cursor',None)==identity:return self.latest_snapshot
            self.latest_snapshot=self.snapshot_store.append(snapshot_body(self,s.tree,s.memory,provenance='initial_or_generation_seed'))
            self._snapshot_cursor=identity
            return self.latest_snapshot

    def tick(self):
        if self.read_only:return False
        s=self.scheduler
        if s.inflight or s.state not in ('running','stepping_one') or not s.pending_events:return False
        candidate=next((cut for cut in self.candidate_cuts if cut>s.semantic_committed_seq),self.last)
        cap=min(s.static_visible_seq,candidate,self.prefix_caps.get((s.replay_generation,s.semantic_committed_seq),self.last))
        packet,budget=self.source.next_packet(s.semantic_committed_seq,cap,bounded_tree=s.tree,semantic_memory=s.memory,contract=self.contract,protocol=self.protocol)
        ticket=s.begin(packet)
        repair_key=(ticket['generation'],ticket['source_epoch'],ticket['route'],packet['identity']['request_hash'])
        # A second round of the same request must not forget the first repair.
        # Never carry feedback into a different prefix, route epoch or replay.
        repair=self.repair_feedback.get(repair_key)
        self.repair_feedback={repair_key:repair} if repair else {}
        bound=binding(packet,generation=ticket['generation'],source_epoch=ticket['source_epoch']) if self.protocol=='declarative' else None
        for attempt in range(2):
            identity=packet['identity']['request_hash']
            index=self.attempt_indices.get(identity,0);self.attempt_indices[identity]=index+1
            route=dict(selection=self.selection,mode=self.mode,protocol=self.protocol,prompt_sha=self.template['sha256'],compiler_revision=bound['compiler_revision'] if bound else None,generation=ticket['generation'],source_epoch=ticket['source_epoch'],mapping_hash=bound['mapping_hash'] if bound else None)
            jid=job_id(packet,route,self.template['revision'],index)
            body=dict(job_id=jid,packet=packet,prompt_revision=self.template['revision'],protocol=self.protocol,prompt_sha=self.template['sha256'],reasoning_mode=self.mode,pinned_selection=self.selection,max_tokens=2048,timeout_ms=60000 if self.mode=='follow_host' else 25000)
            if bound:body.update(mapping_hash=bound['mapping_hash'],compiler_revision=bound['compiler_revision'],replay_generation=ticket['generation'],source_epoch=ticket['source_epoch'])
            if repair:body['repair_context']=repair
            started=time.monotonic();record=dict(packet=packet,budget=budget,job_id=jid,attempt_index=attempt,request_attempt_index=index,bridge_instance_id=getattr(self.client,'instance',None),parent_cut_id=candidate,status='pending',real_native_receipt=False,protocol=self.protocol,prompt_revision=self.template['revision'],prompt_sha=self.template['sha256'])
            try:
                result=self.client.invoke(body,on_job=lambda j:setattr(self,'current_job',j))
                record['bridge_result']=result
                if result['state']!='succeeded':
                    record['status']=result['state'];self.records.append(record);s.fail_round(ticket);return False
                text=result['result']['text'];receipt=result['result']['receipt']
                valid_receipt=receipt.get('transport')=='ctx.llm.prepareCall().stream' and receipt.get('finish_kind')=='stop'
                record['real_native_receipt']=valid_receipt and not self.unit_fixture
                if not valid_receipt and not self.unit_fixture:raise ValueError('native_receipt_required')
                if not self.unit_fixture and (receipt.get('protocol')!=self.protocol or receipt.get('prompt_sha')!=self.template['sha256']):raise ValueError('receipt_protocol_template_mismatch')
                if bound and not self.unit_fixture and any(receipt.get(k)!=body[k] for k in ('mapping_hash','compiler_revision','replay_generation','source_epoch')):raise ValueError('receipt_routing_binding_mismatch')
                if bound:compiled=compile_ir(packet,text,bound=bound,generation=ticket['generation'],source_epoch=ticket['source_epoch'])
                else:
                    compiled=validate(text)
                    if 'assessment' in compiled['alignment_check']:raise ValueError('host_assessment_not_model_writable')
                reduction=reduce_tree(s.tree,s.memory,packet,compiled);t,m,proposal=reduction
                sentinels=copy.deepcopy(self.preview_sentinels);previews={};proposals={}
                for mode,sent in sentinels.items():proposals[mode],previews[mode]=sent.apply(packet,proposal,mode)
                proposal=proposals[self.sensitivity];display=previews[self.sensitivity]
                markers=list(reduction.boundary_markers)
                for marker in boundaries(t,proposal,reduction.batch_diff):
                    if not any((b['node_id'],b['boundary_kind'])==(marker['node_id'],marker['boundary_kind']) for b in markers):markers.append(marker)
                with s.lock:
                    snapshot_record=dict(record,proposal=proposal,display_previews=previews,batch_diff=reduction.batch_diff,boundary_markers=markers)
                    def persist(next_tree,next_memory):
                        if self.snapshot_store is not None:
                            self.latest_snapshot=self.snapshot_store.append(snapshot_body(self,next_tree,next_memory,snapshot_record))
                    if not s.commit(ticket,t,m,before_publish=persist):record['status']='stale_result';self.records.append(record);return False
                    if self.snapshot_store is not None:
                        self._snapshot_cursor=(s.replay_generation,s.source_epoch,s.route_binding_id,t['version'],s.semantic_committed_seq)
                        record['snapshot_id']=self.latest_snapshot['snapshot_id']
                    self.preview_sentinels=sentinels;self.sentinel=sentinels[self.sensitivity]
                    record.update(status='committed',tree=t,proposal=proposal,display=display,display_previews=previews,
                                  batch_diff=reduction.batch_diff,boundary_markers=markers,replay_generation=ticket['generation'])
                    self.records.append(record)
                    self.repair_feedback.pop(repair_key,None)
                    self.reader_error=None
                derived_started=time.monotonic();self.update_read_models();record['read_models_ms']=(time.monotonic()-derived_started)*1000
                return True
            except OpBudgetExceeded as e:
                try:cut=smaller_prefix(packet)
                except CompileError as indivisible:
                    record.update(status='indivisible_operation_budget',compiled_ops=e.count,compile_error_code=indivisible.code,error_path=indivisible.path)
                    self.records.append(record);s.fail_round(ticket);s.state='degraded_paused';return False
                record.update(status='operation_budget_repack',compiled_ops=e.count,next_prefix_cut=cut)
                self.records.append(record)
                if s.repack(ticket):self.prefix_caps[(s.replay_generation,s.semantic_committed_seq)]=cut
                return False
            except (ValueError,KeyError,TypeError) as e:
                record.update(status='protocol_failed',error_code=type(e).__name__)
                if hasattr(e,'path'):record.update(error_path=e.path,compile_error_code=e.code)
                # Redact even invalid model-supplied handles, then bound UTF-8 bytes
                # to the bridge limit (a character limit is unsafe for CJK).
                safe='校验失败：'+str(e)
                from offline_trace.dataset import Redactor
                r=Redactor(b'local-repair-diagnostics-key-12345');discover(r,safe);repair=redact_export(r,safe)
                repair=repair.encode('utf-8')[:2048].decode('utf-8',errors='ignore')
                record['repair_diagnostic']=repair
                self.records.append(record)
                if not s.current(ticket):return False
                self.repair_feedback[repair_key]=repair
                if str(e).startswith(('job_status_uncertain','job_admission_uncertain')):
                    s.fail_round(ticket);s.state='degraded_paused';return False
            except SnapshotError as e:
                self.reader_error=str(e)
                record.update(status='snapshot_persistence_failed',error_code=str(e));self.records.append(record)
                s.fail_round(ticket);s.state='degraded_paused';return False
            except Exception as e:
                record.update(status='transport_failed',error_code=type(e).__name__);self.records.append(record)
                s.fail_round(ticket);s.state='degraded_paused';return False
            finally:
                record['wall_ms']=(time.monotonic()-started)*1000
                if self.read_models is not None:
                    try:self.read_models.usage.record(self,record)
                    except Exception as e:
                        self.usage_persistence_failures+=1;self.reader_warnings=(self.reader_warnings+['usage:'+type(e).__name__])[-10:]
        s.fail_round(ticket);return False

    def cancel(self):
        self.scheduler.pause(True)
        return self.client.cancel(self.current_job) if self.current_job else None


def preflight(tape_path,output,first,last):
    output=Path(output);output.mkdir(parents=True,exist_ok=False);(output/'.gitignore').write_text('*\n',encoding='utf-8')
    with Tape(tape_path) as tape:
        if not tape.first<=first<=last<=tape.last:raise ValueError('invalid_turn_range')
        source=PrefixSource([tape.envelope(i) for i in range(tape.first,last+1)],redaction_key=b'frozen-preflight-budget-key-12345')
        after=first-1;cuts=[];sizes=[]
        while after<last:
            p,b=source.next_packet(after,last,bounded_tree=empty_tree(tape.manifest['dataset_id'],after))
            after=p['identity']['through_seq'];cuts.append(after);sizes.append(b['input_bytes'])
        manifest=dict(schema='humanloop.translator-eval/v1',status='budget_preflight_only',real_native_calls=0,source_sha256=tape.manifest['decoded_sha256'],dataset_id=tape.manifest['dataset_id'],first_seq=first,last_seq=last,warmup='raw prefix from tape.first through first-1; no invented semantic tree',candidate_cuts=cuts,max_packet_bytes=max(sizes),packet_limit=12288,semantic_reserve=4096,prompt_revision=REVISION,prompt_sha=prompt_hash(),human_readability='not_evaluated')
        manifest['code_sha']=code_hash()
        save(output/'manifest.json',manifest)
        return manifest


def equivalent_configs(configs):
    a=bool(configs.get('A1') and configs.get('A1')==configs.get('A2'))
    b=bool(configs.get('B1') and configs.get('B1')==configs.get('B2'))
    return dict(equivalent_a=a,equivalent_b=b,equivalent_config_not_ablation=a or b)


def evaluate(tape_path,output,first,last,client,host_session_id,baseline_manifest,contract_b,protocol='imperative',few_shot=False):
    output=Path(output);output.mkdir(parents=True,exist_ok=False);(output/'.gitignore').write_text('*\n',encoding='utf-8')
    selected=client.selection(host_session_id)
    with Tape(tape_path) as tape:
        if baseline_manifest['source_sha256']!=tape.manifest['decoded_sha256'] or baseline_manifest['first_seq']!=first or baseline_manifest['last_seq']!=last:raise ValueError('baseline_mismatch')
        source=PrefixSource([tape.envelope(i) for i in range(tape.first,last+1)])
        # One experiment-scoped key across all four arms; keep it private.
        import secrets
        key=secrets.token_bytes(32);(output/'redaction.key').write_bytes(key);source.options['redaction_key']=key
        selected_template=template(protocol,few_shot)
        manifest=copy.deepcopy(baseline_manifest);manifest.update(status='running',selection=selected,arms={},real_native_calls=0,baseline_code_sha=baseline_manifest.get('code_sha'),baseline_prompt_sha=baseline_manifest.get('prompt_sha'),code_sha=code_hash(),prompt_sha=selected_template['sha256'],prompt_revision=selected_template['revision'],protocol=protocol,few_shot=few_shot)
        save(output/'manifest.json',manifest)
        all_records=[];arms={}
        for arm,mode,contract in [('A1','lowest_supported',None),('A2','follow_host',None),('B1','lowest_supported',contract_b),('B2','follow_host',contract_b)]:
            run=TranslationRun(source,client,selected,first=first,last=last,contract=contract,mode=mode,candidate_cuts=baseline_manifest['candidate_cuts'],protocol=protocol,few_shot=few_shot)
            run.scheduler.resume()
            while run.scheduler.pending_events and run.scheduler.state=='running':
                run.tick()
                live=all_records+[dict(record,arm=arm) for record in run.records]
                (output/'trace.jsonl').write_text(''.join(wire(r)+'\n' for r in live),encoding='utf-8')
                manifest['real_native_calls']=sum(bool(r.get('bridge_result',{}).get('result',{}).get('receipt',r.get('bridge_result',{}).get('receipt') or {}).get('dispatch_ms') is not None) for r in live)
                save(output/'manifest.json',manifest)
            arm_records=run.records
            for record in arm_records:record['arm']=arm
            all_records+=arm_records
            arms[arm]=dict(status='complete' if run.scheduler.semantic_committed_seq==last else 'partial',semantic_committed_seq=run.scheduler.semantic_committed_seq,source_events_covered=run.scheduler.semantic_committed_seq-first+1,attempts=len(arm_records),committed_batches=sum(r['status']=='committed' for r in arm_records),protocol_failures=sum(r['status']=='protocol_failed' for r in arm_records),real_native_receipts=sum(r['real_native_receipt'] for r in arm_records))
            arms[arm]['alignment_assessment']=assessment_counts(arm_records)
            (output/'trace.jsonl').write_text(''.join(wire(r)+'\n' for r in all_records),encoding='utf-8')
            manifest['arms']=arms;save(output/'manifest.json',manifest)
        from offline_trace.dataset import Redactor
        write_review(output/'review.html',all_records,Redactor(key))
        configs={arm:next((r['bridge_result']['result']['receipt']['resolved_config'] for r in all_records if r['arm']==arm and r.get('bridge_result',{}).get('state')=='succeeded'),None) for arm in arms}
        times=sorted(r['wall_ms'] for r in all_records)
        receipts=[r.get('bridge_result',{}).get('result',{}).get('receipt') or r.get('bridge_result',{}).get('receipt') for r in all_records]
        receipts=[r for r in receipts if r]
        metrics=dict(status='complete' if all(a['status']=='complete' for a in arms.values()) else 'partial',arms=arms,real_native_receipts=sum(a['real_native_receipts'] for a in arms.values()),resolved_config=configs,usage='raw per-attempt chunks in private trace; normalized totals unavailable',total_input_tokens=None,total_output_tokens=None,total_reasoning_tokens=None,human_readability='not_evaluated',total_attempt_wall_ms=sum(times),attempt_latency_ms=dict(p50=times[len(times)//2] if times else None,p90=times[min(len(times)-1,int(len(times)*.9))] if times else None,max=max(times) if times else None),ttft_text_ms=[r.get('ttft_text_ms') for r in receipts],all_native_dispatch_receipts=sum(r.get('dispatch_ms') is not None for r in receipts))
        metrics.update(equivalent_configs(configs));metrics.update(jitter_metrics(all_records))
        metrics['alignment_assessment']=assessment_counts(all_records)
        save(output/'metrics.json',metrics);manifest['status']=metrics['status'];save(output/'manifest.json',manifest)
        return metrics
