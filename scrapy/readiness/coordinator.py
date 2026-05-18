"""The :class:`ReadinessCoordinator` helper.

The coordinator is a helper tightly coupled to the scheduler. It keeps
per-session evaluator collections for parked requests, routes readiness
notifications back into the right evaluators, and tells the scheduler when a
parked request becomes ready or times out.

The coordinator never owns request lifecycle decisions itself: parking,
dequeueing, re-enqueueing and persistence remain the scheduler's job. The
scheduler supplies ``on_ready`` / ``on_timeout`` callbacks for that.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Optional

from .checks import ReadinessValidationContext
from .config import ReadinessConfig
from .evaluator import ReadinessEvaluator
from .models import ReadinessEvent
from .registry import ReadinessRegistry

__all__ = ["ReadinessEntry", "ReadinessCoordinator"]

UNKEYED_SESSION = "<unkeyed>"

EntryCallback = Callable[["ReadinessEntry"], Any]


@dataclass
class ReadinessEntry:
    """Bookkeeping for one readiness-tracked request."""

    request: Any
    config: ReadinessConfig
    evaluator: ReadinessEvaluator
    session_key: str
    created_at: float = field(default_factory=time.monotonic)
    deadline: Optional[float] = None
    parked: bool = False
    #: One of ``pending``, ``ready``, ``timed_out``, ``cancelled``.
    state: str = "pending"
    _timer: Optional[asyncio.TimerHandle] = field(default=None, repr=False)

    @property
    def is_ready(self) -> bool:
        return self.evaluator.is_ready


class ReadinessCoordinator:
    """Per-session evaluator bookkeeping and callback fanout for the scheduler."""

    def __init__(
        self,
        registry: ReadinessRegistry,
        *,
        emit: Optional[Callable[[ReadinessEvent], Any]] = None,
        on_ready: Optional[EntryCallback] = None,
        on_timeout: Optional[EntryCallback] = None,
    ) -> None:
        self._registry = registry
        self._emit = emit
        self._on_ready = on_ready
        self._on_timeout = on_timeout
        self._by_session: dict[str, list[ReadinessEntry]] = defaultdict(list)
        self._evaluator_to_entry: dict[int, ReadinessEntry] = {}
        self.stats: dict[str, int] = defaultdict(int)

    # -- tracking ----------------------------------------------------------

    async def track(
        self,
        request: Any,
        config: ReadinessConfig,
        context: ReadinessValidationContext,
    ) -> ReadinessEntry:
        """Evaluate ``request``'s readiness, parking it if not immediately ready.

        Returns a :class:`ReadinessEntry`. When ``entry.is_ready`` is true the
        request was never parked and can be downloaded immediately.
        """
        session_key = context.session_key or config.session or UNKEYED_SESSION
        evaluator = ReadinessEvaluator(
            config,
            self._registry,
            context,
            request,
            emit=self._emit,
            on_resolved=self._handle_resolved,
        )
        deadline = (
            time.monotonic() + config.timeout if config.timeout else None
        )
        entry = ReadinessEntry(
            request=request,
            config=config,
            evaluator=evaluator,
            session_key=session_key,
            deadline=deadline,
        )
        self._evaluator_to_entry[id(evaluator)] = entry

        await evaluator.evaluate()
        if evaluator.is_ready:
            entry.state = "ready"
            self._evaluator_to_entry.pop(id(evaluator), None)
            await evaluator.cleanup()
            return entry

        # Not ready: park it for callback-driven or polled resolution.
        entry.parked = True
        self._by_session[session_key].append(entry)
        self.stats["readiness/parked_count"] += 1
        self._record("readiness_request_parked", entry)
        self._arm_timeout(entry)
        return entry

    # -- notification fanout ----------------------------------------------

    async def notify_session(self, session_key: str) -> list[ReadinessEntry]:
        """Re-poll every parked evaluator for ``session_key``.

        Used when shared session state changes in a way that is not delivered
        as a per-check event (the bounded fallback path).
        """
        resumed: list[ReadinessEntry] = []
        for entry in list(self._by_session.get(session_key, ())):
            if entry.state != "pending":
                continue
            await entry.evaluator.poll()
            if entry.evaluator.is_ready and entry.state == "ready":
                resumed.append(entry)
        return resumed

    def session_entries(self, session_key: str) -> list[ReadinessEntry]:
        """Return parked entries for a session (introspection / tests)."""
        return list(self._by_session.get(session_key, ()))

    @property
    def parked_count(self) -> int:
        return sum(len(v) for v in self._by_session.values())

    # -- lifecycle ---------------------------------------------------------

    async def cancel(self, entry: ReadinessEntry) -> None:
        """Stop tracking ``entry`` and tear down its listeners."""
        if entry.state == "pending":
            entry.state = "cancelled"
        self._discard(entry)
        await entry.evaluator.cleanup()

    def _handle_resolved(self, evaluator: ReadinessEvaluator) -> Awaitable[None]:
        """Evaluator callback fired when its DAG fully resolves."""
        return self._resume(evaluator)

    async def _resume(self, evaluator: ReadinessEvaluator) -> None:
        entry = self._evaluator_to_entry.get(id(evaluator))
        if entry is None or entry.state != "pending":
            return
        entry.state = "ready"
        self._discard(entry)
        await evaluator.cleanup()
        self.stats["readiness/resumed_count"] += 1
        self._record("readiness_request_resumed", entry)
        await _maybe_await(self._on_ready, entry)

    def _arm_timeout(self, entry: ReadinessEntry) -> None:
        if not entry.config.timeout:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - track() is always async
            return
        entry._timer = loop.call_later(
            entry.config.timeout, lambda: asyncio.ensure_future(self._expire(entry))
        )

    async def _expire(self, entry: ReadinessEntry) -> None:
        if entry.state != "pending":
            return
        entry.state = "timed_out"
        self._discard(entry)
        await entry.evaluator.cleanup()
        self.stats["readiness/timeout_count"] += 1
        self._record(
            "readiness_timeout",
            entry,
            report=entry.evaluator.not_ready_report(),
        )
        await _maybe_await(self._on_timeout, entry)

    def _discard(self, entry: ReadinessEntry) -> None:
        bucket = self._by_session.get(entry.session_key)
        if bucket and entry in bucket:
            bucket.remove(entry)
        if bucket is not None and not bucket:
            self._by_session.pop(entry.session_key, None)
        self._evaluator_to_entry.pop(id(entry.evaluator), None)
        if entry._timer is not None:
            entry._timer.cancel()
            entry._timer = None

    # -- telemetry ---------------------------------------------------------

    def _record(self, name: str, entry: ReadinessEntry, **payload: Any) -> None:
        if self._emit is None:
            return
        self._emit(
            ReadinessEvent(
                name=name,
                backend=entry.config.backend,
                session_key=entry.session_key,
                payload=payload,
            )
        )


async def _maybe_await(callback: Optional[EntryCallback], entry: ReadinessEntry) -> None:
    if callback is None:
        return
    outcome = callback(entry)
    if asyncio.iscoroutine(outcome):
        await outcome
