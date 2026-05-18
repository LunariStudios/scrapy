"""Scheduler-side readiness support.

:class:`SchedulerReadinessSupport` is the bridge between the Scrapy scheduler
and the readiness framework. The scheduler owns request lifecycle decisions;
this helper owns evaluator bookkeeping, runtime-context assembly, completion
tracking and telemetry fanout.

A readiness-enabled request is *parked* (kept off the download queues) until
its :class:`~scrapy.readiness.config.ReadinessConfig` resolves, then handed
back to the scheduler's normal queues. Requests without ``request.readiness``
are completely unaffected.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .checks import ReadinessValidationContext
from .coordinator import ReadinessCoordinator, ReadinessEntry
from .models import ReadinessEvent
from .registry import ReadinessRegistry
from .signals import SIGNALS_BY_EVENT_NAME

if TYPE_CHECKING:
    from scrapy.core.scheduler import Scheduler
    from scrapy.crawler import Crawler
    from scrapy.http.request import Request
    from scrapy.spiders import Spider

logger = logging.getLogger(__name__)

#: meta flag marking a request that already cleared readiness; such requests
#: skip the readiness branch and flow straight onto the download queues.
RESOLVED_META = "_readiness_resolved"
#: meta key a spider sets so other requests can declare a dependency on this
#: request's completion via ``RequestCompletedCheckConfig.request_reference``.
REFERENCE_META = "readiness_reference"


class SchedulerReadinessSupport:
    """Per-crawl readiness helper owned by a :class:`Scheduler` instance."""

    def __init__(self, scheduler: Scheduler, crawler: Crawler | None) -> None:
        self._scheduler = scheduler
        self._crawler = crawler
        settings = crawler.settings if crawler is not None else None
        self._stats = getattr(crawler, "stats", None) if crawler is not None else None
        self._signals = getattr(crawler, "signals", None) if crawler is not None else None

        registry = ReadinessRegistry.from_settings(settings)
        self.coordinator = ReadinessCoordinator(
            registry,
            emit=self._emit,
            on_ready=self._on_ready,
            on_timeout=self._on_timeout,
        )
        #: Number of requests parked or with an in-flight evaluation.
        self._parked = 0
        #: Shared, live request-completion state read by request-dependency
        #: checks; mutated as the scheduler observes requests finishing.
        self._request_states: dict[str, str] = {}
        self._completion_listeners: list[Callable[..., Any]] = []
        self._predicates: dict[str, Callable[..., Any]] = _load_predicates(settings)

    # -- scheduler lifecycle ----------------------------------------------

    def on_open(self, spider: Spider) -> None:
        if self._signals is not None:
            from scrapy import signals as scrapy_signals

            self._signals.connect(
                self._on_response, signal=scrapy_signals.response_received
            )

    def on_close(self) -> None:
        for entry in self._all_entries():
            asyncio.ensure_future(self.coordinator.cancel(entry))

    @property
    def pending_count(self) -> int:
        """Requests parked or mid-evaluation, not yet on the download queues."""
        return self._parked

    def parked_requests(self) -> list[Request]:
        """Return the requests currently parked in readiness wait queues.

        Used by schedulers that must surface parked requests on shutdown
        (e.g. to refund them to a backing queue).
        """
        return [entry.request for entry in self._all_entries()]

    # -- enqueue path ------------------------------------------------------

    def handle(self, request: Request) -> bool:
        """Park ``request`` and kick off its readiness evaluation.

        The dupefilter has already been applied by the scheduler. Returns
        ``True`` so the engine treats the request as accepted.
        """
        self._parked += 1
        context = self._build_context(request)
        try:
            future = asyncio.ensure_future(
                self.coordinator.track(request, request.readiness, context)
            )
        except RuntimeError:
            # No asyncio event loop: readiness needs the asyncio reactor.
            self._parked -= 1
            logger.error(
                "readiness requires the asyncio reactor; downloading %(request)s "
                "without readiness gating",
                {"request": request},
            )
            self._scheduler._readiness_accept(request)
            return True
        future.add_done_callback(lambda f: self._on_track_done(request, f))
        return True

    def _on_track_done(self, request: Request, future: asyncio.Future) -> None:
        try:
            entry = future.result()
        except Exception:  # noqa: BLE001
            logger.exception("readiness evaluation failed for %r", request)
            self._fail_request(request, "readiness-error", [])
            self._parked -= 1
            return
        if entry.is_ready:
            # Resolved during the initial sweep; it was never parked.
            self._release(request)

    # -- coordinator callbacks --------------------------------------------

    def _on_ready(self, entry: ReadinessEntry) -> None:
        self._release(entry.request)

    def _on_timeout(self, entry: ReadinessEntry) -> None:
        policy = entry.config.effective_policy
        request = entry.request
        self._parked = max(0, self._parked - 1)
        if policy.on_timeout == "fail_open":
            request.meta["readiness_bypassed"] = True
            logger.warning("readiness timed out; failing open for %r", request)
            self._requeue(request)
        elif policy.on_timeout == "reschedule":
            request.meta["readiness_rescheduled"] = True
            logger.warning("readiness timed out; rescheduling %r", request)
            self._requeue(request)
        else:  # fail_closed
            logger.error("readiness timed out; failing closed for %r", request)
            self._fail_request(
                request, "readiness-timeout", entry.evaluator.not_ready_report()
            )

    def _release(self, request: Request) -> None:
        """Hand a now-ready request back to the scheduler's normal queues."""
        self._parked = max(0, self._parked - 1)
        self._requeue(request)

    def _requeue(self, request: Request) -> None:
        request.meta[RESOLVED_META] = True
        self._scheduler._readiness_accept(request)
        self._poke_engine()

    def _fail_request(
        self, request: Request, reason: str, report: list[dict[str, Any]]
    ) -> None:
        if self._stats is not None:
            self._stats.inc_value("readiness/fail_closed_count")
        if self._signals is not None:
            from scrapy import signals as scrapy_signals

            self._signals.send_catch_log(
                signal=scrapy_signals.request_dropped,
                request=request,
                spider=getattr(self._scheduler, "spider", None),
            )
        logger.error(
            "readiness check unmet for %(request)s (%(reason)s): %(report)s",
            {"request": request, "reason": reason, "report": report},
        )

    # -- request completion tracking -------------------------------------

    def _on_response(self, response: Any, request: Request, spider: Spider) -> None:
        reference = request.meta.get(REFERENCE_META)
        if not reference:
            return
        self._request_states[str(reference)] = "finished"
        self._fire_completion_listeners()

    def add_completion_listener(self, callback: Callable[..., Any]) -> None:
        self._completion_listeners.append(callback)

    def remove_completion_listener(self, callback: Callable[..., Any]) -> None:
        if callback in self._completion_listeners:
            self._completion_listeners.remove(callback)

    def _fire_completion_listeners(self) -> None:
        for listener in list(self._completion_listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001
                logger.exception("readiness completion listener failed")

    # -- context assembly --------------------------------------------------

    def _build_context(self, request: Request) -> ReadinessValidationContext:
        readiness = request.readiness
        session_key = readiness.session if readiness is not None else None
        context = ReadinessValidationContext(
            scheduler=self._scheduler,
            crawler=self._crawler,
            session_key=session_key,
            predicates=self._predicates,
            request_states=self._request_states,
        )
        provider = getattr(self._crawler, "readiness_runtime_provider", None)
        if callable(provider):
            # Resolve handles lazily on every (re)evaluation: the browser
            # context for this session may only be created after parking.
            context.runtime_provider = lambda: provider(session_key, request) or {}
            context.resolve_runtime()
        return context

    # -- telemetry ---------------------------------------------------------

    def _emit(self, event: ReadinessEvent) -> None:
        if self._stats is not None:
            self._stats.inc_value(f"readiness/{event.name}")
            kind = event.payload.get("kind")
            if kind and event.name == "readiness_check_passed":
                self._stats.inc_value(f"readiness/check/{kind}/pass_count")
            elif kind and event.name == "readiness_check_failed":
                self._stats.inc_value(f"readiness/check/{kind}/fail_count")
        signal = SIGNALS_BY_EVENT_NAME.get(event.name)
        if signal is not None and self._signals is not None:
            self._signals.send_catch_log(signal=signal, event=event)

    # -- helpers -----------------------------------------------------------

    def _all_entries(self) -> list[ReadinessEntry]:
        entries: list[ReadinessEntry] = []
        for bucket in self.coordinator._by_session.values():  # noqa: SLF001
            entries.extend(bucket)
        return entries

    def _poke_engine(self) -> None:
        """Nudge the engine so it polls the scheduler for the resumed request."""
        engine = getattr(self._crawler, "engine", None)
        if engine is None:
            return
        slot = getattr(engine, "_slot", None) or getattr(engine, "slot", None)
        nextcall = getattr(slot, "nextcall", None)
        if nextcall is not None:
            try:
                nextcall.schedule()
            except Exception:  # noqa: BLE001
                pass


class ReadinessSchedulerMixin:
    """Mixin that adds readiness parking to a scheduler.

    A host scheduler gains readiness support by:

    #. inheriting this mixin;
    #. calling :meth:`_readiness_open` from ``open()`` and
       :meth:`_readiness_close` from ``close()``;
    #. routing requests through :meth:`_readiness_try_park` at whatever point
       it owns request admission (enqueue for a local scheduler, dequeue for a
       queue-backed one);
    #. including :attr:`_readiness_pending_count` in its length/pending checks;
    #. implementing :meth:`_readiness_accept` to place a now-ready request onto
       its own ready path.

    The mixin intentionally hooks no method itself: different schedulers
    intercept requests at different lifecycle points.
    """

    #: Set by :meth:`_readiness_open`; ``None`` before the scheduler is opened.
    _readiness: SchedulerReadinessSupport | None = None

    # -- lifecycle ---------------------------------------------------------

    def _readiness_open(self, spider: Spider) -> None:
        """Initialize readiness support. Call from the scheduler's ``open()``."""
        crawler = getattr(self, "crawler", None) or getattr(self, "_crawler", None)
        self._readiness = SchedulerReadinessSupport(self, crawler)
        self._readiness.on_open(spider)

    def _readiness_close(self) -> None:
        """Tear down readiness support. Call from the scheduler's ``close()``."""
        if self._readiness is not None:
            self._readiness.on_close()

    # -- admission ---------------------------------------------------------

    def _readiness_try_park(self, request: Request) -> bool:
        """Park ``request`` if it declares unmet readiness requirements.

        Returns ``True`` when the request was parked (the caller must not
        serve or enqueue it); ``False`` when it has no ``request.readiness``
        or already cleared readiness, in which case the caller proceeds
        normally.
        """
        if self._readiness is None:
            return False
        if getattr(request, "readiness", None) is None:
            return False
        if request.meta.get(RESOLVED_META):
            return False
        return self._readiness.handle(request)

    @property
    def _readiness_pending_count(self) -> int:
        """Count of requests parked by readiness, for length/pending checks."""
        return self._readiness.pending_count if self._readiness is not None else 0

    def _readiness_parked_requests(self) -> list[Request]:
        """Requests currently parked, e.g. for shutdown refund handling."""
        if self._readiness is None:
            return []
        return self._readiness.parked_requests()

    # -- completion listeners (used by RequestDependencyReadinessCheck) ----

    def register_readiness_completion_listener(
        self, callback: Callable[..., Any]
    ) -> None:
        """Register a callback fired when a tracked request completes."""
        if self._readiness is not None:
            self._readiness.add_completion_listener(callback)

    def unregister_readiness_completion_listener(
        self, callback: Callable[..., Any]
    ) -> None:
        if self._readiness is not None:
            self._readiness.remove_completion_listener(callback)

    # -- host contract -----------------------------------------------------

    def _readiness_accept(self, request: Request) -> None:
        """Place a now-ready request onto the scheduler's ready path.

        Implemented by each concrete scheduler: a local scheduler pushes onto
        its priority queues; a queue-backed scheduler appends to its local
        pending deque.
        """
        raise NotImplementedError


def _load_predicates(settings: Any) -> dict[str, Callable[..., Any]]:
    """Resolve named page predicates from ``SCRAPY_READINESS_PREDICATES``."""
    if settings is None:
        return {}
    try:
        from scrapy.utils.misc import load_object
    except Exception:  # noqa: BLE001
        return {}
    raw = (
        settings.getdict("SCRAPY_READINESS_PREDICATES")
        if hasattr(settings, "getdict")
        else dict(settings.get("SCRAPY_READINESS_PREDICATES", {}) or {})
    )
    predicates: dict[str, Callable[..., Any]] = {}
    for name, path in raw.items():
        predicates[name] = load_object(path) if isinstance(path, str) else path
    return predicates
