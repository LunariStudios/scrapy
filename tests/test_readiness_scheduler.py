"""Tests for scheduler-side readiness integration (SchedulerReadinessSupport)."""

import asyncio
from collections import defaultdict

from scrapy import Request, signals as scrapy_signals
from scrapy.readiness import (
    PagePredicateCheckConfig,
    ReadinessConfig,
    ReadinessPolicy,
    RequestCompletedCheckConfig,
)
from scrapy.readiness.integration import (
    ReadinessSchedulerMixin,
    SchedulerReadinessSupport,
)


# --- module-level predicates referenced via SCRAPY_READINESS_PREDICATES ----


def always_ready(request, context):
    return True


def never_ready(request, context):
    return False


# --- test doubles ----------------------------------------------------------


class FakeStats:
    def __init__(self):
        self.values = defaultdict(int)

    def inc_value(self, key, count=1, start=0):
        self.values[key] += count

    def set_value(self, key, value):
        self.values[key] = value


class FakeSignals:
    def __init__(self):
        self._handlers = []

    def connect(self, handler, signal):
        self._handlers.append((handler, signal))

    def send_catch_log(self, signal=None, **kwargs):
        kwargs.pop("sender", None)
        for handler, registered in self._handlers:
            if registered is signal:
                handler(**kwargs)

    # readiness telemetry uses keyword `signal=`; completion uses the same.
    send_catch_log_deferred = send_catch_log


class FakeSettings:
    def __init__(self, data=None):
        self._data = data or {}

    def getdict(self, key, default=None):
        return dict(self._data.get(key, {}) or {})

    def get(self, key, default=None):
        return self._data.get(key, default)


class FakeCrawler:
    def __init__(self, settings=None):
        self.settings = settings or FakeSettings()
        self.stats = FakeStats()
        self.signals = FakeSignals()
        self.engine = None
        self.readiness_runtime_provider = None


class FakeScheduler:
    def __init__(self):
        self.spider = "spider"
        self.queue = []

    def _readiness_accept(self, request):
        self.queue.append(request)


def _support(predicates=None):
    settings = FakeSettings(
        {"SCRAPY_READINESS_PREDICATES": predicates or {}}
    )
    crawler = FakeCrawler(settings)
    scheduler = FakeScheduler()
    support = SchedulerReadinessSupport(scheduler, crawler)
    support.on_open("spider")
    return support, scheduler, crawler


async def _wait_for(predicate, timeout=2.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


def run_async(coro_fn):
    def wrapper(*args, **kwargs):
        return asyncio.run(coro_fn(*args, **kwargs))

    wrapper.__name__ = coro_fn.__name__
    return wrapper


_PREDICATES = {
    "always": "tests.test_readiness_scheduler.always_ready",
    "never": "tests.test_readiness_scheduler.never_ready",
}


# --- tests -----------------------------------------------------------------


@run_async
async def test_immediately_ready_request_is_requeued_without_parking():
    support, scheduler, _ = _support(_PREDICATES)
    config = ReadinessConfig(
        session="browser:default",
        checks=[PagePredicateCheckConfig(id="p", predicate="always")],
    )
    request = Request("https://example.com", readiness=config)

    assert support.handle(request) is True
    assert await _wait_for(lambda: scheduler.queue == [request])
    assert support.pending_count == 0
    assert request.meta["_readiness_resolved"] is True


@run_async
async def test_not_ready_request_is_parked():
    support, scheduler, _ = _support(_PREDICATES)
    config = ReadinessConfig(
        checks=[PagePredicateCheckConfig(id="p", predicate="never")]
    )
    request = Request("https://example.com", readiness=config)

    support.handle(request)
    await asyncio.sleep(0.05)
    assert scheduler.queue == []
    assert support.pending_count == 1


@run_async
async def test_parked_request_resumes_on_referenced_request_completion():
    support, scheduler, crawler = _support()
    config = ReadinessConfig(
        checks=[
            RequestCompletedCheckConfig(
                id="seed", request_reference="seed:bootstrap"
            )
        ]
    )
    request = Request("https://example.com", readiness=config)
    support.handle(request)
    assert await _wait_for(lambda: support.pending_count == 1)

    # The scheduler observes the referenced request completing.
    seed = Request(
        "https://example.com/seed", meta={"readiness_reference": "seed:bootstrap"}
    )
    crawler.signals.send_catch_log(
        signal=scrapy_signals.response_received,
        response=None,
        request=seed,
        spider="spider",
    )

    assert await _wait_for(lambda: scheduler.queue == [request])
    assert support.pending_count == 0


@run_async
async def test_timeout_fail_closed_drops_request():
    support, scheduler, crawler = _support(_PREDICATES)
    dropped = []
    crawler.signals.connect(
        lambda **kw: dropped.append(kw.get("request")),
        scrapy_signals.request_dropped,
    )
    config = ReadinessConfig(
        timeout=0.05,
        checks=[PagePredicateCheckConfig(id="p", predicate="never")],
        policy=ReadinessPolicy(on_timeout="fail_closed"),
    )
    request = Request("https://example.com", readiness=config)
    support.handle(request)

    assert await _wait_for(lambda: support.pending_count == 0)
    assert scheduler.queue == []
    assert dropped == [request]
    assert crawler.stats.values["readiness/fail_closed_count"] == 1


@run_async
async def test_timeout_fail_open_requeues_request():
    support, scheduler, _ = _support(_PREDICATES)
    config = ReadinessConfig(
        timeout=0.05,
        checks=[PagePredicateCheckConfig(id="p", predicate="never")],
        policy=ReadinessPolicy(on_timeout="fail_open"),
    )
    request = Request("https://example.com", readiness=config)
    support.handle(request)

    assert await _wait_for(lambda: scheduler.queue == [request])
    assert request.meta["readiness_bypassed"] is True
    assert support.pending_count == 0


@run_async
async def test_readiness_telemetry_signals_are_emitted():
    support, _scheduler, crawler = _support(_PREDICATES)
    seen = []
    for name in ("readiness_request_parked", "readiness_check_failed"):
        from scrapy.readiness.signals import SIGNALS_BY_EVENT_NAME

        crawler.signals.connect(
            lambda event=None, **kw: seen.append(event.name),
            SIGNALS_BY_EVENT_NAME[name],
        )
    config = ReadinessConfig(
        checks=[PagePredicateCheckConfig(id="p", predicate="never")]
    )
    support.handle(Request("https://example.com", readiness=config))
    await asyncio.sleep(0.05)
    assert "readiness_request_parked" in seen
    assert "readiness_check_failed" in seen


@run_async
async def test_runtime_provider_supplies_playwright_handles():
    support, _scheduler, crawler = _support(_PREDICATES)
    captured = {}

    def provider(session_key, request):
        captured["session"] = session_key
        return {"context": "BROWSER_CTX", "page": "PAGE"}

    crawler.readiness_runtime_provider = provider
    config = ReadinessConfig(
        session="browser:default",
        checks=[PagePredicateCheckConfig(id="p", predicate="never")],
    )
    context = support._build_context(Request("https://example.com", readiness=config))
    assert captured["session"] == "browser:default"
    assert context.playwright_context == "BROWSER_CTX"
    assert context.playwright_page == "PAGE"


# --- ReadinessSchedulerMixin contract --------------------------------------


class MixinHost(ReadinessSchedulerMixin):
    """Minimal scheduler-like host exercising the mixin contract."""

    def __init__(self, crawler):
        self.crawler = crawler
        self.spider = "spider"
        self.accepted = []

    def _readiness_accept(self, request):
        self.accepted.append(request)


def _mixin_host(predicates=None):
    crawler = FakeCrawler(
        FakeSettings({"SCRAPY_READINESS_PREDICATES": predicates or {}})
    )
    host = MixinHost(crawler)
    host._readiness_open("spider")
    return host


def test_mixin_passes_through_request_without_readiness():
    host = _mixin_host()
    assert host._readiness_try_park(Request("https://example.com")) is False
    assert host._readiness_pending_count == 0


def test_mixin_skips_already_resolved_request():
    host = _mixin_host(_PREDICATES)
    config = ReadinessConfig(checks=[PagePredicateCheckConfig(id="p", predicate="never")])
    request = Request("https://example.com", readiness=config)
    request.meta["_readiness_resolved"] = True
    assert host._readiness_try_park(request) is False


@run_async
async def test_mixin_parks_then_accepts_ready_request():
    host = _mixin_host(_PREDICATES)
    config = ReadinessConfig(
        checks=[PagePredicateCheckConfig(id="p", predicate="always")]
    )
    request = Request("https://example.com", readiness=config)
    assert host._readiness_try_park(request) is True
    assert await _wait_for(lambda: host.accepted == [request])
    assert host._readiness_pending_count == 0


@run_async
async def test_mixin_keeps_unready_request_parked():
    host = _mixin_host(_PREDICATES)
    config = ReadinessConfig(
        checks=[PagePredicateCheckConfig(id="p", predicate="never")]
    )
    request = Request("https://example.com", readiness=config)
    assert host._readiness_try_park(request) is True
    await asyncio.sleep(0.05)
    assert host.accepted == []
    assert host._readiness_pending_count == 1
    assert host._readiness_parked_requests() == [request]
