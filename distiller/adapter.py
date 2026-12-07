"""Explicit replay reset/rebuild semantics, compatible with Driver.subscribe."""
from .core import Distiller
import secrets


class ReplayConsumer:
    def __init__(self, driver, **options):
        if driver.cursor != driver.tape.first - 1:
            raise ValueError("attach at the beginning; then explicitly rebuild_to(cutoff)")
        self.driver, self.options = driver, options
        self.options.setdefault("redaction_key", secrets.token_bytes(32))
        self.engine, self.ready = self._new(), True
        self.generation = driver.generation
        self.dispose = driver.subscribe(self.on_event, self.on_reset)

    def _new(self):
        return Distiller(dict(self.driver.context(), first_seq=self.driver.tape.first), **self.options)

    def on_reset(self, reset):
        self.engine = self._new()
        self.generation = reset["generation"]
        self.ready = reset["through_seq"] == self.driver.tape.first - 1

    def on_event(self, event):
        if not self.ready or event.get("replay", {}).get("generation") != self.generation:
            raise ValueError("reset invalidated static state; explicitly rebuild_to before continuing")
        result = self.engine.ingest(event)
        if not result["replayed"] and self.driver.cursor == self.driver.tape.last:
            for gap in self.driver.tape.manifest.get("gaps", []):
                self.engine.gaps.append(dict(kind="terminal_capture_gap", visible_at=self.driver.cursor, detail=gap))

    def rebuild_to(self, seq):
        if type(seq) is not int or not self.driver.tape.first - 1 <= seq <= self.driver.tape.last:
            raise ValueError("invalid static rebuild cutoff")
        self.driver.seek(self.driver.tape.first - 1)
        while self.driver.cursor < seq:
            self.driver.next_event()
        return dict(through_seq=seq, generation=self.generation, model_calls=0, rebuild="explicit_linear_prefix")
