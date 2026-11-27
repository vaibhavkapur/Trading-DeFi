"""Discrete-event scheduler with deterministic priority queue and optional SimPy backend.

Ordering invariant:
Events are strictly ordered by (timestamp_ms, priority, insertion_seq) so ties at the
same millisecond execute deterministically across platforms and Python versions.
"""

from __future__ import annotations

import heapq
from typing import Callable, List, Optional, Tuple

from cex_dex_sim.errors import UnsupportedInputError

try:
    import simpy  # type: ignore

    _SIMPY_AVAILABLE = True
except ImportError:  # pragma: no cover - optional dependency
    simpy = None
    _SIMPY_AVAILABLE = False


def is_simpy_available() -> bool:
    return _SIMPY_AVAILABLE


class EventScheduler:
    """Zero-dependency deterministic discrete-event scheduler backed by stdlib heapq."""

    backend_name: str = "stdlib_heap"

    def __init__(self) -> None:
        self._now_ms: int = 0
        self._seq: int = 0
        self._queue: List[Tuple[int, int, int, str, Callable[[], None]]] = []

    @property
    def now_ms(self) -> int:
        return self._now_ms

    def schedule_at(
        self,
        timestamp_ms: int,
        callback: Callable[[], None],
        *,
        priority: int = 50,
        label: str = "",
    ) -> None:
        if timestamp_ms < self._now_ms:
            raise ValueError(
                f"Cannot schedule event {label!r} in the past: {timestamp_ms} < {self._now_ms}"
            )
        self._seq += 1
        heapq.heappush(self._queue, (timestamp_ms, priority, self._seq, label, callback))

    def schedule_in(
        self,
        delay_ms: int,
        callback: Callable[[], None],
        *,
        priority: int = 50,
        label: str = "",
    ) -> None:
        if delay_ms < 0:
            raise ValueError(f"delay_ms must be non-negative, got {delay_ms}")
        self.schedule_at(self._now_ms + delay_ms, callback, priority=priority, label=label)

    def run(self, until_ms: Optional[int] = None) -> int:
        """Process scheduled events up to `until_ms` (or until empty). Returns events processed."""
        processed = 0
        while self._queue:
            ts, _, _, _, cb = self._queue[0]
            if until_ms is not None and ts > until_ms:
                break
            heapq.heappop(self._queue)
            self._now_ms = ts
            cb()
            processed += 1
        if until_ms is not None and until_ms > self._now_ms:
            self._now_ms = until_ms
        return processed


class SimPyEventScheduler(EventScheduler):
    """Optional SimPy-backed scheduler implementing the exact same contract."""

    backend_name: str = "simpy"

    def __init__(self) -> None:
        if not _SIMPY_AVAILABLE:
            raise UnsupportedInputError(
                "SimPy backend requested but 'simpy' is not installed. "
                "Install optional extra `pip install -e '.[simpy]'` or use scheduler_backend='stdlib_heap'.",
                details={"requested_backend": "simpy", "available_backends": ["stdlib_heap"]},
            )
        super().__init__()
        self._env = simpy.Environment(initial_time=0)
        self._processed = 0

    @property
    def now_ms(self) -> int:
        return int(self._env.now)

    def schedule_at(
        self,
        timestamp_ms: int,
        callback: Callable[[], None],
        *,
        priority: int = 50,
        label: str = "",
    ) -> None:
        delay = timestamp_ms - self.now_ms
        if delay < 0:
            raise ValueError(f"Cannot schedule event {label!r} in the past: {timestamp_ms} < {self.now_ms}")
        self._seq += 1

        def _proc():
            yield self._env.timeout(delay)
            callback()
            self._processed += 1

        self._env.process(_proc())

    def run(self, until_ms: Optional[int] = None) -> int:
        self._env.run(until=until_ms)
        return self._processed


def create_scheduler(backend: str = "stdlib_heap") -> EventScheduler:
    """Factory returning the requested discrete-event scheduler backend."""
    if backend == "stdlib_heap":
        return EventScheduler()
    if backend == "simpy":
        return SimPyEventScheduler()
    raise UnsupportedInputError(
        f"Unsupported scheduler_backend: {backend!r}",
        details={"scheduler_backend": backend, "supported": ["stdlib_heap", "simpy"]},
    )
