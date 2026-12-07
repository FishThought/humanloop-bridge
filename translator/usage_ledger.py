# coding: utf-8
"""Idempotent all-attempt usage. Unknown schemas stay unknown, never zero."""
import json
import math
from distiller.signals import digest,wire

FIELDS=('input_tokens','cache_read_tokens','output_tokens','reasoning_tokens','total_tokens')


def normalize(chunks):
    unknown={k:None for k in FIELDS}
    if not chunks:return dict(unknown,status='missing',cache_accounting='unknown',reasoning_accounting='unknown')
    if any(not isinstance(c,dict) for c in chunks):return dict(unknown,status='unknown_schema')
    names=('inputTokens','cacheReadTokens','outputTokens','reasoningTokens','totalTokens')
    if len(chunks)>1 and not all(c.get('usageSemantics')=='cumulative' for c in chunks):return dict(unknown,status='ambiguous_chunk_semantics')
    for c in chunks:
        if not all(type(c.get(k)) is int and c[k]>=0 for k in ('inputTokens','outputTokens','totalTokens')):return dict(unknown,status='unknown_schema')
        if any(k in c and (type(c[k]) is not int or c[k]<0) for k in names):return dict(unknown,status='invalid_counters')
    # Only monotonic snapshots can be treated as cumulative. Never sum chunks.
    for old,new in zip(chunks,chunks[1:]):
        if any(k in old and k in new and new[k]<old[k] for k in names):return dict(unknown,status='ambiguous_chunk_semantics')
    c=chunks[-1];i,o,t=c['inputTokens'],c['outputTokens'],c['totalTokens'];cache=c.get('cacheReadTokens')
    if t==i+o:accounting='included_in_input_or_unreported' if cache is None else 'included_in_input';gross=i
    elif cache is not None and t==i+cache+o:accounting='additional_to_input';gross=i+cache
    else:return dict(unknown,status='unreconciled_total')
    if cache is not None and accounting=='included_in_input' and cache>i:return dict(unknown,status='invalid_cache_subset')
    reasoning=c.get('reasoningTokens')
    if reasoning is not None and reasoning>o:return dict(unknown,status='unknown_reasoning_accounting')
    return dict(input_tokens=gross,cache_read_tokens=cache,output_tokens=o,reasoning_tokens=reasoning,total_tokens=t,
                status='reported',cache_accounting=accounting,reasoning_accounting='included_in_output' if reasoning is not None else 'unreported',
                normalization='camel_case_arithmetic_checked_final_or_monotonic_snapshot')


class UsageLedger:
    def __init__(self,store):
        self.store=store
        with store.lock,store.db:store.db.execute('CREATE TABLE IF NOT EXISTS reader_usage (job_key TEXT PRIMARY KEY, run TEXT NOT NULL, observed_seq INTEGER NOT NULL, body TEXT NOT NULL)')

    def record(self,run,record):
        if run.unit_fixture:return
        b=record.get('bridge_result',{});result=b.get('result') or {};receipt=result.get('receipt') or b.get('receipt') or {}
        if receipt.get('transport') not in (None,'ctx.llm.prepareCall().stream'):return
        job=record.get('job_id')
        if not job:return
        instance=record.get('bridge_instance_id')
        key=digest(dict(instance=instance or run.tree_run_id,job_id=job))
        packet=record.get('packet',{});seq=packet.get('identity',{}).get('through_seq',run.scheduler.raw_seen_seq)
        normalized=normalize(receipt.get('usage_chunks',[]))
        item=dict(job_key=key,job_id=job,observed_seq=seq,status=record.get('status'),usage=normalized,
                  raw_usage_chunks=receipt.get('usage_chunks',[]),dispatch_known=receipt.get('dispatch_ms') is not None,
                  request_hash=packet.get('identity',{}).get('request_hash'),attempt_index=record.get('request_attempt_index',record.get('attempt_index')),
                  timeout_missing_usage=normalized['status']=='missing' and ('timeout' in record.get('status','').lower() or receipt.get('cancel_requested',False)),
                  cohort=dict(config=receipt.get('resolved_config'),prompt_sha=record.get('prompt_sha')),
                  input_characters=len(wire(packet)),text_bytes=receipt.get('text_bytes'),
                  dedupe_confidence='bridge_instance_and_job' if instance else 'job_within_tree_run_bridge_instance_missing')
        with self.store.lock,self.store.db:
            old=self.store.db.execute('SELECT body FROM reader_usage WHERE job_key=?',(key,)).fetchone()
            if old:
                previous=json.loads(old[0])
                if previous['raw_usage_chunks']!=item['raw_usage_chunks']:raise ValueError('usage_job_receipt_conflict')
                return
            self.store.db.execute('INSERT INTO reader_usage VALUES (?,?,?,?)',(key,run.tree_run_id,seq,wire(item)))

    def entries(self,run_id,as_of=None):
        with self.store.lock:
            rows=self.store.db.execute('SELECT body FROM reader_usage WHERE run=? AND observed_seq<=? ORDER BY rowid',(run_id,as_of if as_of is not None else 2**62)).fetchall()
        return [json.loads(x[0]) for x in rows]

    def summary(self,run_id,as_of=None):
        rows=self.entries(run_id,as_of);reported=[r for r in rows if r['usage']['status']=='reported']
        sums={k:dict(reported_subtotal=sum(r['usage'][k] for r in reported if r['usage'].get(k) is not None),
                     missing_jobs=sum(r['usage'].get(k) is None for r in rows)) for k in FIELDS}
        missing=[r for r in rows if r['usage']['status']!='reported'];estimates=[self.estimate_input(run_id,r['input_characters'],r['cohort'],as_of) for r in missing]
        return dict(as_of_seq=as_of,attempts=len(rows),reported_jobs=len(reported),missing_or_unknown_jobs=len(rows)-len(reported),
                    dispatched_known=sum(r['dispatch_known'] for r in rows),retries=len(rows)-len({r.get('request_hash') or r['job_key'] for r in rows}),
                    timeout_missing_usage=sum(r['timeout_missing_usage'] for r in rows),totals=sums,
                    scope='snapshot_known_subtotal' if as_of is not None else 'current_observed_all_attempts',
                    estimates_replace_reported=False,reasoning_not_inferred=True,
                    estimates=dict(input_only_subtotal=sum(x['estimate'] for x in estimates if x.get('estimate') is not None),
                                   estimated_jobs=sum(x.get('estimate') is not None for x in estimates),unestimated_jobs=sum(x.get('estimate') is None for x in estimates),
                                   label='approximate_input_only_not_formal_bill',output_and_reasoning=None),
                    dedupe_ambiguous_jobs=sum(r['dedupe_confidence']!='bridge_instance_and_job' for r in rows))

    def estimate_input(self,run_id,characters,cohort,as_of=None):
        rows=[r for r in self.entries(run_id,as_of) if r['cohort']==cohort and r['usage']['status']=='reported']
        if len(rows)<20 or len({r['input_characters'] for r in rows})<3:return dict(status='uncalibrated',sample_count=len(rows),estimate=None)
        x=[r['input_characters'] for r in rows];y=[r['usage']['input_tokens'] for r in rows]
        mx=sum(x)/len(x);my=sum(y)/len(y);variance=sum((v-mx)**2 for v in x)
        slope=sum((a-mx)*(b-my) for a,b in zip(x,y))/variance;intercept=my-slope*mx
        if slope<0:return dict(status='uncalibrated_nonmonotonic',sample_count=len(rows),estimate=None)
        error=max(abs(b-(slope*a+intercept)) for a,b in zip(x,y))
        if not min(x)<=characters<=max(x):return dict(status='outside_calibration_range',sample_count=len(rows),estimate=None)
        value=max(0,slope*characters+intercept)
        return dict(status='approximate_not_bill',sample_count=len(rows),estimate=math.ceil(value),
                    empirical_error_band=[max(0,math.floor(value-error)),math.ceil(value+error)],
                    band_is_not_confidence_interval=True,method='cohort_linear_packet_characters_plus_fixed_prompt_intercept')
