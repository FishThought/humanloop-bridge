"""Monotonic clock scheduler; subscribers only see the delivered prefix."""
import copy
import time
import uuid

from .state import apply
from .store import valid_number


class Driver:
    def __init__(self, tape, mode="original", speed=1.0, max_gap_ms=2000,
                 clock=time.monotonic, sleeper=time.sleep):
        if mode not in ("original", "compressed", "step"):
            raise ValueError("unknown playback mode")
        if not valid_number(speed) or speed <= 0:
            raise ValueError("speed must be positive and finite")
        if not valid_number(max_gap_ms) or max_gap_ms < 0:
            raise ValueError("max gap must be finite and nonnegative")
        self.tape, self.mode, self.speed, self.max_gap_ms = tape, mode, speed, max_gap_ms
        self.clock, self.sleeper = clock, sleeper
        self.replay_id, self.generation, self.delivery_index = str(uuid.uuid4()), 0, 0
        self.cursor = tape.first - 1
        self._state = tape.state_at(self.cursor)
        self.running, self._due, self._remaining = False, None, None
        self._subscribers, self._resets = [], []
        self.consumer_errors = []
        self.timing_anomalies = []

    @property
    def state(self):
        return copy.deepcopy(self._state)

    def context(self):
        """Only immutable header and the present cut; no future event summaries."""
        return dict(schema="humanloop.replay-context/v1", replay_id=self.replay_id,
                    generation=self.generation, dataset_id=self.tape.manifest["dataset_id"],
                    session_id=self.tape.manifest.get("session_id"),
                    header=copy.deepcopy(self.tape.manifest.get("header")),
                    prior_state_unknown=self.tape.manifest["prior_state_unknown"],
                    through_seq=self.cursor)

    def subscribe(self, on_event, on_reset=None):
        self._subscribers.append(on_event)
        if on_reset:
            self._resets.append(on_reset)

        def dispose():
            if on_event in self._subscribers:
                self._subscribers.remove(on_event)
            if on_reset in self._resets:
                self._resets.remove(on_reset)
        return dispose

    def is_current(self, generation, through_seq):
        return (generation == self.generation and isinstance(through_seq, int)
                and not isinstance(through_seq, bool)
                and self.tape.first - 1 <= through_seq <= self.cursor)

    def seek(self, seq):
        # No forward callback replay or model cost is implicit in a seek.
        state = self.tape.state_at(seq)
        self.pause()
        self.generation += 1
        self.cursor, self._state = seq, state
        self._due, self._remaining = None, None
        reset = dict(type="replay/reset", replay_id=self.replay_id, generation=self.generation,
                     through_seq=seq, state=self.state, context=self.context())
        for callback in list(self._resets):
            callback(copy.deepcopy(reset))
        return reset

    def seek_time(self, time_ms):
        return self.seek(self.tape.seq_at_time(time_ms))

    def _gap(self, previous, following):
        if previous < self.tape.first:
            return 0.0
        a = self.tape.event(previous).get("time")
        b = self.tape.event(following).get("time")
        if not valid_number(a) or not valid_number(b) or b < a:
            issue = dict(after_seq=previous, through_seq=following, kind="missing_or_reversed_time")
            if issue not in self.timing_anomalies:
                self.timing_anomalies.append(issue)
            return 0.0
        gap = b - a
        if self.mode == "compressed":
            gap = min(gap, self.max_gap_ms)
        return gap / 1000.0 / self.speed

    def play(self):
        if self.mode == "step":
            raise ValueError("step mode uses next_event/next_step")
        if self.cursor >= self.tape.last or self.running:
            return
        delay = self._remaining if self._remaining is not None else self._gap(self.cursor, self.cursor + 1)
        self._due, self._remaining, self.running = self.clock() + delay, None, True

    def pause(self):
        if self.running and self._due is not None:
            self._remaining = max(0.0, self._due - self.clock())
        self.running = False

    def set_speed(self, speed):
        if not valid_number(speed) or speed <= 0:
            raise ValueError("speed must be positive and finite")
        old = self.speed
        if self.running:
            remaining = max(0.0, self._due - self.clock())
            self._due = self.clock() + remaining * old / speed
        elif self._remaining is not None:
            self._remaining *= old / speed
        self.speed = speed

    def _deliver(self, due=None):
        seq = self.cursor + 1
        event = self.tape.envelope(seq)
        now = self.clock()
        self.cursor = seq
        apply(self._state, event["payload"])
        self.delivery_index += 1
        event["replay"] = dict(id=self.replay_id, generation=self.generation,
                               delivery_index=self.delivery_index, emitted_at_monotonic=now,
                               scheduling_lateness_ms=max(0.0, (now - due) * 1000) if due is not None else None,
                               mode=self.mode, speed=self.speed)
        for callback in list(self._subscribers):
            try:
                callback(copy.deepcopy(event))
            except Exception as exc:
                self.consumer_errors.append(dict(seq=seq, generation=self.generation, error=str(exc)))
                self.pause()
                raise
        return event

    def next_event(self):
        if self.running:
            raise ValueError("pause before manual stepping")
        if self.cursor >= self.tape.last:
            return None
        self._remaining = None
        return self._deliver()

    def next_step(self):
        if self.running:
            raise ValueError("pause before manual stepping")
        end, delivered = self.tape.step_end_after(self.cursor), []
        while self.cursor < end:
            delivered.append(self.next_event())
        return delivered

    def poll(self, limit=100):
        if limit < 1:
            raise ValueError("poll limit must be positive")
        delivered = []
        while self.running and self.cursor < self.tape.last and self.clock() >= self._due and len(delivered) < limit:
            due, generation = self._due, self.generation
            delivered.append(self._deliver(due))
            if self.generation != generation:
                break
            if self.cursor >= self.tape.last:
                self.running, self._remaining = False, None
            elif self.running:
                self._due = due + self._gap(self.cursor, self.cursor + 1)
            else:
                self._remaining = self._gap(self.cursor, self.cursor + 1)
        return delivered

    def run(self, through_seq=None):
        end = self.tape.last if through_seq is None else through_seq
        if not self.cursor <= end <= self.tape.last:
            raise ValueError("invalid playback end")
        if self.mode == "step":
            while self.cursor < end:
                self.next_event()
            return
        self.play()
        while self.running and self.cursor < end:
            self.poll(limit=1)
            if self.running and self.cursor < end:
                self.sleeper(min(0.05, max(0.0, self._due - self.clock())))
        self.pause()
