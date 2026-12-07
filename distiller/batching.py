"""Single-pass prefix-safe byte splitting. No future-backed packet construction."""
from .core import Distiller
from .packet import build_input


class PacketBatcher:
    def __init__(self, context=None, max_bytes=12288, max_events=48, **engine_options):
        if type(max_events) is not int or max_events < 1:raise ValueError('max_events must be positive')
        self.engine=Distiller(context,**engine_options)
        self.max_bytes,self.max_events=max_bytes,max_events
        self.after=None
        self.last_good=None
        self.emitted=[]

    def _candidate(self):
        return build_input(self.engine,self.after,max_bytes=self.max_bytes)

    def _emit(self,item):
        packet,budget=item
        if budget['status']!='ready_preflight':raise ValueError('indivisible packet exceeds byte budget; increase budget or inspect protected record')
        if packet['identity']['through_seq']<=self.after:return []
        self.after=packet['identity']['through_seq'];self.last_good=None
        result=dict(packet=packet,budget=budget)
        self.emitted.append(dict(after_seq=packet['identity']['after_seq'],through_seq=self.after,input_bytes=budget['input_bytes']))
        return [result]

    def ingest(self,envelope):
        result=self.engine.ingest(envelope)
        if result['replayed']:return []
        if self.after is None:self.after=self.engine.first_seq-1
        # Check at every source event so even a late, oversized result can split
        # behind the last known-good prefix without importing future memory.
        candidate=self._candidate();output=[]
        if candidate[1]['status']=='packet_too_large':
            if self.last_good is not None:
                output+=self._emit(self.last_good)
                candidate=self._candidate()
            if candidate[1]['status']=='packet_too_large':
                raise ValueError('indivisible packet exceeds byte budget; no source events were silently skipped')
        self.last_good=candidate
        kind=envelope['payload'].get('type')
        if self.engine.cursor-self.after>=self.max_events or kind in ('turn/end','user/message','todo/write','human/intervention'):
            output+=self._emit(candidate)
        return output

    def finish(self):
        if self.after is None or self.after==self.engine.cursor:return []
        return self._emit(self._candidate())
