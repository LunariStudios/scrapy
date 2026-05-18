"""The readiness evaluator: compiles checks into a DAG and resolves them.

The evaluator builds one DAG per request, runs an initial sweep over current
state, lets checks subscribe to future events, and re-evaluates dependents in
dependency order as checks notify readiness.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from typing import Any, Optional

from .checks import ReadinessCheck, ReadinessValidationContext
from .config import ReadinessConfig
from .grapphs import AdjacencyList, breadth_first_dependents
from .models import ReadinessEvent, ReadinessResult
from .registry import ReadinessRegistry

__all__ = ["ReadinessEvaluator"]

EmitEvent = Callable[[ReadinessEvent], Any]


class ReadinessEvaluator:
    """Resolves a request's :class:`ReadinessConfig` against runtime state.

    Lifecycle:

    #. :meth:`evaluate` runs the initial sweep (root checks first, descendants
       as their dependencies pass).
    #. checks that are not yet ready subscribe to events and later call the
       per-check notifier, which routes into :meth:`notify`.
    #. :meth:`poll` provides a bounded fallback path when the policy allows it.
    #. :meth:`cleanup` tears down every listener a check installed.
    """

    def __init__(
        self,
        config: ReadinessConfig,
        registry: ReadinessRegistry,
        context: ReadinessValidationContext,
        request: Any = None,
        *,
        emit: Optional[EmitEvent] = None,
        on_resolved: Optional[Callable[["ReadinessEvaluator"], Any]] = None,
    ) -> None:
        self._config = config
        self._context = context
        self._request = request
        self._emit = emit
        self._on_resolved = on_resolved
        self._lock = asyncio.Lock()

        self._graph: AdjacencyList = AdjacencyList()
        self._checks: dict[str, ReadinessCheck] = {}
        self._results: dict[str, Optional[ReadinessResult]] = {}
        self._started: set[str] = set()
        self._resolved = False
        #: Every ReadinessEvent emitted during this evaluator's lifetime.
        self.events: list[ReadinessEvent] = []

        self._build(registry)

    # -- construction ------------------------------------------------------

    def _build(self, registry: ReadinessRegistry) -> None:
        """Compile the readiness DAG and instantiate concrete checks."""
        # ReadinessConfig.validate() already rejected duplicate ids, missing
        # dependencies and self-dependencies; here we add cycle detection.
        for cfg in self._config.checks:
            self._graph.add_vertex(cfg.id, cfg)
            self._results[cfg.id] = None
        for cfg in self._config.checks:
            for dep in cfg.depends_on:
                self._graph.connect(dep, cfg.id, None)
        if self._graph.has_cycle():
            raise ValueError(
                "readiness configuration contains a dependency cycle"
            )
        for cfg in self._config.checks:
            self._checks[cfg.id] = registry.create(cfg)

    # -- public state ------------------------------------------------------

    @property
    def is_ready(self) -> bool:
        """``True`` when every check has produced a passing result."""
        return all(
            r is not None and r.ready for r in self._results.values()
        )

    @property
    def resolved(self) -> bool:
        """``True`` once the request has been observed fully ready."""
        return self._resolved

    @property
    def results(self) -> dict[str, Optional[ReadinessResult]]:
        return dict(self._results)

    def has_fatal(self) -> bool:
        """``True`` if any check failed unrecoverably (``retryable=False``)."""
        return any(
            r is not None and not r.ready and not r.retryable
            for r in self._results.values()
        )

    def not_ready_report(self) -> list[dict[str, Any]]:
        """Structured diagnostics naming each unmet check and observed state."""
        report: list[dict[str, Any]] = []
        for cid in self._graph.indices():
            result = self._results.get(cid)
            if result is not None and result.ready:
                continue
            report.append(
                {
                    "id": cid,
                    "kind": self._checks[cid].config.kind,
                    "evaluated": result is not None,
                    "reason": result.reason if result else "not evaluated",
                    "retryable": result.retryable if result else True,
                    "observed_state": result.observed_state if result else None,
                }
            )
        return report

    # -- evaluation --------------------------------------------------------

    async def evaluate(self) -> bool:
        """Run the initial sweep and return whether the request is ready."""
        async with self._lock:
            seeds = deque(self._graph.roots())
            await self._process(seeds)
            self._finalize_if_ready()
        return self.is_ready

    async def notify(self, check_id: str) -> bool:
        """Re-evaluate ``check_id`` (and unblocked dependents) after an event."""
        async with self._lock:
            if self._resolved or check_id not in self._checks:
                return self.is_ready
            await self._process(deque([check_id]))
            self._finalize_if_ready()
        return self.is_ready

    async def poll(self) -> bool:
        """Bounded fallback: re-run every eligible, not-yet-passing check."""
        async with self._lock:
            if self._resolved:
                return True
            pending = deque(
                cid
                for cid in self._graph.indices()
                if not self._is_passing(cid) and self._eligible(cid)
            )
            await self._process(pending)
            self._finalize_if_ready()
        return self.is_ready

    async def cleanup(self) -> None:
        """Tear down every listener installed by the checks."""
        for check in self._checks.values():
            await check.cleanup()
        await self._context.run_cleanups()

    # -- internals ---------------------------------------------------------

    def _is_passing(self, check_id: str) -> bool:
        result = self._results.get(check_id)
        return result is not None and result.ready

    def _eligible(self, check_id: str) -> bool:
        """A check is eligible once all its declared dependencies pass."""
        return all(
            self._is_passing(src) for src, _edge in self._graph.incoming(check_id)
        )

    async def _process(self, queue: "deque[str]") -> None:
        """Drain ``queue``, evaluating eligible checks and cascading dependents."""
        while queue:
            cid = queue.popleft()
            if self._is_passing(cid) or not self._eligible(cid):
                continue
            result = await self._run_check(cid)
            self._results[cid] = result
            if result.ready:
                for neighbor, _edge in self._graph.edges_from(cid):
                    queue.append(neighbor)

    async def _run_check(self, cid: str) -> ReadinessResult:
        check = self._checks[cid]
        notify = self._make_notifier(cid)
        # Refresh runtime handles: they may only appear after parking.
        self._context.resolve_runtime()
        first_time = cid not in self._started
        self._started.add(cid)
        self._record("readiness_check_evaluated", cid)
        try:
            if first_time:
                result = await check.validate(self._request, self._context, notify)
            else:
                result = await check.revalidate(self._request, self._context, notify)
        except Exception as exc:  # noqa: BLE001 - a raising check is a failed check
            result = ReadinessResult.not_ready(
                f"check {cid!r} raised {type(exc).__name__}: {exc}",
                retryable=False,
                observed_state=str(exc),
            )
        if result.ready:
            self._record("readiness_check_passed", cid, result)
        else:
            self._record("readiness_check_failed", cid, result)
        return result

    def _make_notifier(self, cid: str) -> Callable[[str], Any]:
        async def _notify(check_id: str = cid) -> None:
            await self.notify(check_id)

        return _notify

    def _finalize_if_ready(self) -> None:
        if self.is_ready and not self._resolved:
            self._resolved = True
            self._record("readiness_request_ready")
            if self._on_resolved is not None:
                outcome = self._on_resolved(self)
                if asyncio.iscoroutine(outcome):
                    asyncio.ensure_future(outcome)

    def _record(
        self,
        name: str,
        check_id: Optional[str] = None,
        result: Optional[ReadinessResult] = None,
    ) -> None:
        payload: dict[str, Any] = {}
        if check_id is not None:
            payload["check_id"] = check_id
            payload["kind"] = self._checks[check_id].config.kind
        if result is not None:
            payload["result"] = result.to_state()
        event = ReadinessEvent(
            name=name,
            backend=self._config.backend,
            session_key=self._context.session_key or self._config.session or "",
            payload=payload,
        )
        self.events.append(event)
        if self._emit is not None:
            self._emit(event)

    # -- introspection helpers --------------------------------------------

    def dependents_of(self, check_id: str) -> list[str]:
        """Return checks transitively dependent on ``check_id`` (debug aid)."""
        return [
            neighbor
            for _current, neighbor, _edge in breadth_first_dependents(
                self._graph, check_id
            )
        ]
