"""Observer-only dispatch bookkeeping. No source tool or Agent control calls."""
import copy
import threading
from functools import wraps
from distiller.signals import digest


def synchronized(fn):
    @wraps(fn)
    def call(self,*args,**kwargs):
        with self.lock:return fn(self,*args,**kwargs)
    return call


class Scheduler:
    def __init__(self,tree,route_binding_id='unbound',source_epoch=0):
        self.lock=threading.RLock();self.tree=copy.deepcopy(tree);self.memory={}
        self.raw_seen_seq=self.static_visible_seq=self.semantic_committed_seq=tree['through_seq']
        self.replay_generation=0;self.source_epoch=source_epoch;self.route_binding_id=route_binding_id
        self.state='paused';self.inflight=None;self.serial=0;self.failed_rounds={};self.history={tree['through_seq']:(copy.deepcopy(tree),{})}
        self.ledger=[]

    @property
    def pending_events(self):return self.static_visible_seq-self.semantic_committed_seq

    @synchronized
    def observe(self,raw_seen_seq,static_visible_seq):
        if not self.raw_seen_seq<=raw_seen_seq or not self.static_visible_seq<=static_visible_seq<=raw_seen_seq:raise ValueError('nonmonotonic_observation')
        self.raw_seen_seq=raw_seen_seq;self.static_visible_seq=static_visible_seq

    @synchronized
    def pause(self,immediate=False):
        cancel=copy.deepcopy(self.inflight) if immediate else None
        if immediate:
            self.inflight=None;self.state='paused'
        else:self.state='pausing_after_inflight' if self.inflight else 'paused'
        return cancel

    @synchronized
    def resume(self):
        if self.inflight and self.state=='stepping_one':raise ValueError('step_inflight')
        self.state='running'

    @synchronized
    def step(self):
        if self.inflight or self.state not in ('paused','degraded_paused'):raise ValueError('step_requires_paused')
        self.state='stepping_one'

    @synchronized
    def begin(self,packet):
        if self.inflight or self.state not in ('running','stepping_one'):raise ValueError('dispatch_not_allowed')
        i=packet['identity']
        if i['after_seq']!=self.semantic_committed_seq or not i['after_seq']<i['through_seq']<=self.static_visible_seq or i['base_tree_version']!=self.tree['version']:raise ValueError('packet_cursor_mismatch')
        self.serial+=1
        ticket=dict(serial=self.serial,generation=self.replay_generation,source_epoch=self.source_epoch,route=self.route_binding_id,
                    request_hash=i['request_hash'],after_seq=i['after_seq'],through_seq=i['through_seq'],base_tree_version=self.tree['version'])
        self.inflight=ticket
        return copy.deepcopy(ticket)

    @synchronized
    def current(self,ticket):return self.inflight==ticket and ticket['generation']==self.replay_generation and ticket['source_epoch']==self.source_epoch and ticket['route']==self.route_binding_id

    @synchronized
    def commit(self,ticket,tree,memory,before_publish=None):
        if not self.current(ticket):self.ledger.append(dict(kind='stale_result',ticket=ticket));return False
        if tree.get('dataset_id')!=self.tree['dataset_id'] or tree.get('through_seq')!=ticket['through_seq'] or tree.get('version')!=ticket['base_tree_version']+1:raise ValueError('invalid_commit_state')
        next_tree=copy.deepcopy(tree);next_memory=copy.deepcopy(memory)
        if before_publish is not None:before_publish(next_tree,next_memory)
        self.tree=next_tree;self.memory=next_memory;self.semantic_committed_seq=ticket['through_seq']
        self.history[self.semantic_committed_seq]=(copy.deepcopy(tree),copy.deepcopy(memory))
        self.inflight=None
        if self.state in ('stepping_one','pausing_after_inflight'):self.state='paused'
        return True

    @synchronized
    def fail_round(self,ticket):
        if not self.current(ticket):return False
        start=self.semantic_committed_seq;self.failed_rounds[start]=self.failed_rounds.get(start,0)+1
        self.inflight=None;self.ledger.append(dict(kind='fallback_static',after_seq=start,through_seq=ticket['through_seq']))
        if self.failed_rounds[start]>=2:self.state='degraded_paused'
        elif self.state in ('stepping_one','pausing_after_inflight'):self.state='paused'
        return True

    @synchronized
    def repack(self,ticket):
        if not self.current(ticket):return False
        self.inflight=None
        self.ledger.append(dict(kind='operation_budget_repack',after_seq=ticket['after_seq'],through_seq=ticket['through_seq']))
        return True

    @synchronized
    def seek(self,seq,*,route_binding_id=None,source_epoch=None,preserve_observed=False):
        if type(seq) is not int or seq<min(self.history):raise ValueError('seek_before_source')
        cancel=copy.deepcopy(self.inflight);self.inflight=None;self.replay_generation+=1
        if route_binding_id is not None:self.route_binding_id=route_binding_id
        if source_epoch is not None:self.source_epoch=source_epoch
        available=[s for s in self.history if s<=seq]
        cut=max(available);self.tree,self.memory=copy.deepcopy(self.history[cut])
        self.semantic_committed_seq=cut
        if preserve_observed:
            self.raw_seen_seq=max(self.raw_seen_seq,seq);self.static_visible_seq=max(self.static_visible_seq,seq)
        else:self.raw_seen_seq=self.static_visible_seq=seq
        self.history={s:v for s,v in self.history.items() if s<=seq};self.failed_rounds={};self.state='paused'
        return cancel


def job_id(packet,route,prompt_revision,attempt_index):
    return digest(dict(request_hash=packet['identity']['request_hash'],route=route,prompt_revision=prompt_revision,attempt_index=attempt_index))
