"""Rebuild only real prefixes; never borrow future results or memory."""
from distiller.core import Distiller
from .packet import finalize_translator_packet, PacketError
import secrets


class PrefixSource:
    def __init__(self,envelopes,**engine_options):
        self.rows=list(envelopes);self.options=engine_options
        self.options.setdefault('redaction_key',secrets.token_bytes(32))
        if not self.rows:raise ValueError('empty_source')
        self.first=self.rows[0]['native_seq'];self.last=self.rows[-1]['native_seq']
        if [r['native_seq'] for r in self.rows]!=list(range(self.first,self.last+1)):raise ValueError('source_not_contiguous')

    def next_packet(self,after_seq,through_seq,*,bounded_tree,semantic_memory=None,contract=None,protocol='imperative',**limits):
        if not self.first-1<=after_seq<through_seq<=self.last:raise ValueError('invalid_prefix_range')
        e=Distiller(dict(dataset_id=self.rows[0]['dataset_id'],session_id=self.rows[0]['session_id'],first_seq=self.first),**self.options)
        good=None
        for row in self.rows[:through_seq-self.first+1]:
            e.ingest(row)
            if e.cursor<=after_seq:continue
            candidate=finalize_translator_packet(e,after_seq,bounded_tree=bounded_tree,semantic_memory=semantic_memory,contract=contract,**limits)
            p,b=candidate
            fits=b['status']=='ready' and b['static_bytes']<=b['static_target_bytes']
            if protocol=='declarative':
                from .compiler import model_view
                from distiller.signals import wire
                b['model_view_bytes']=len(wire(model_view(p)).encode('utf-8'))
                if b['model_view_bytes']>b['max_input_bytes']:
                    if good is not None:return good
                    raise PacketError('indivisible_model_view_too_large')
            elif protocol!='imperative':raise PacketError('unknown_protocol')
            if not fits:
                if good is not None:return good
                # A reserve is a target, not permission to skip a single event that
                # fits the actual joint budget (e.g. a protected diagnostic).
                if b['status']=='ready':return candidate
                raise PacketError('indivisible_packet_too_large')
            good=candidate
        return good
