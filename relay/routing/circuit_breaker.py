"""Circuit breaker per provider.

closed     requests flow; consecutive failures are counted
open       after `failure_threshold` consecutive failures: requests skip this
           provider until `reset_timeout_s` has passed
half_open  after the pause: exactly one probe request is let through.
           Success closes the breaker, failure opens it again.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"


@dataclass
class CircuitBreaker:
    name: str
    failure_threshold: int = 5
    reset_timeout_s: float = 30.0
    clock: Callable[[], float] = time.monotonic
    state: str = CLOSED
    failures: int = 0
    opened_at: float = 0.0
    probe_in_flight: bool = False
    transitions: list[tuple[float, str]] = field(default_factory=list)

    def _set(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.transitions.append((time.time(), state))
            del self.transitions[:-50]

    def current_state(self) -> str:
        if self.state == OPEN and self.clock() - self.opened_at >= self.reset_timeout_s:
            self._set(HALF_OPEN)
            self.probe_in_flight = False
        return self.state

    def allow(self) -> bool:
        """May a request go to this provider now? In half-open state this
        hands out the single probe slot."""
        state = self.current_state()
        if state == CLOSED:
            return True
        if state == HALF_OPEN and not self.probe_in_flight:
            self.probe_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        self.failures = 0
        self.probe_in_flight = False
        self._set(CLOSED)

    def record_failure(self) -> None:
        self.failures += 1
        self.probe_in_flight = False
        if self.state == HALF_OPEN or self.failures >= self.failure_threshold:
            self.opened_at = self.clock()
            self._set(OPEN)

    def release(self) -> None:
        """A request ended without saying anything about provider health
        (e.g. the client's request was invalid): free the probe slot."""
        self.probe_in_flight = False

    def snapshot(self) -> dict:
        return {"state": self.current_state(), "consecutive_failures": self.failures}
