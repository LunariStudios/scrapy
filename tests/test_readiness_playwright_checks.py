"""Unit tests for the built-in Playwright-backed readiness checks."""

import asyncio

from scrapy.readiness import (
    CloudflareClearanceCheckConfig,
    CookiePresentCheckConfig,
    LocalStorageKeyPresentCheckConfig,
    PagePredicateCheckConfig,
    ReadinessValidationContext,
)
from scrapy.readiness.checks import (
    CloudflareClearanceCheck,
    CookiePresentCheck,
    LocalStorageKeyPresentCheck,
    PagePredicateCheck,
)


def run_async(coro_fn):
    def wrapper(*args, **kwargs):
        return asyncio.run(coro_fn(*args, **kwargs))

    wrapper.__name__ = coro_fn.__name__
    return wrapper


async def _noop_notify(check_id):
    return None


# --- Playwright runtime fakes ---------------------------------------------


class FakePwContext:
    def __init__(self, cookies):
        self._cookies = cookies

    async def cookies(self):
        return list(self._cookies)


class FakePage:
    def __init__(self, cookies=None, storage=None):
        self.context = FakePwContext(cookies or [])
        self._storage = storage or {}
        self.handlers: dict[str, list] = {}

    async def evaluate(self, script, *args):
        # Emulates `localStorage.getItem(k) !== null`.
        key = args[0] if args else None
        return key in self._storage

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        if handler in self.handlers.get(event, []):
            self.handlers[event].remove(handler)

    @property
    def listener_count(self):
        return sum(len(v) for v in self.handlers.values())


# --- cookie / cloudflare --------------------------------------------------


@run_async
async def test_cookie_present_check_passes_when_cookie_exists():
    page = FakePage(cookies=[{"name": "cf_clearance"}, {"name": "sid"}])
    ctx = ReadinessValidationContext(playwright_page=page)
    check = CookiePresentCheck(CookiePresentCheckConfig(id="c", cookie="cf_clearance"))
    result = await check.validate(None, ctx, _noop_notify)
    assert result.ready is True
    assert page.listener_count == 0  # ready checks install nothing


@run_async
async def test_cookie_present_check_subscribes_when_missing():
    page = FakePage(cookies=[{"name": "sid"}])
    ctx = ReadinessValidationContext(playwright_page=page)
    check = CookiePresentCheck(CookiePresentCheckConfig(id="c", cookie="cf_clearance"))
    result = await check.validate(None, ctx, _noop_notify)
    assert result.ready is False
    assert result.observed_state == ["sid"]
    assert page.listener_count > 0  # listeners installed for revalidation

    await check.cleanup()
    assert page.listener_count == 0  # cleanup removes them all


@run_async
async def test_cloudflare_clearance_check_validates_immediate_state():
    cleared = FakePage(cookies=[{"name": "cf_clearance"}])
    check = CloudflareClearanceCheck(CloudflareClearanceCheckConfig(id="cf"))
    result = await check.validate(
        None, ReadinessValidationContext(playwright_page=cleared), _noop_notify
    )
    assert result.ready is True

    blocked = FakePage(cookies=[])
    result = await check.validate(
        None, ReadinessValidationContext(playwright_page=blocked), _noop_notify
    )
    assert result.ready is False
    assert result.retryable is True


@run_async
async def test_check_without_runtime_handle_is_retryable_not_ready():
    check = CookiePresentCheck(CookiePresentCheckConfig(id="c", cookie="x"))
    result = await check.validate(None, ReadinessValidationContext(), _noop_notify)
    assert result.ready is False
    assert result.retryable is True


# --- local storage --------------------------------------------------------


@run_async
async def test_local_storage_key_present_check():
    page = FakePage(storage={"z_session_id": "abc"})
    ctx = ReadinessValidationContext(playwright_page=page)
    check = LocalStorageKeyPresentCheck(
        LocalStorageKeyPresentCheckConfig(id="s", key="z_session_id")
    )
    assert (await check.validate(None, ctx, _noop_notify)).ready is True

    missing = LocalStorageKeyPresentCheck(
        LocalStorageKeyPresentCheckConfig(id="s2", key="absent")
    )
    result = await missing.validate(None, ctx, _noop_notify)
    assert result.ready is False
    assert page.listener_count > 0


# --- page predicate -------------------------------------------------------


@run_async
async def test_page_predicate_check_uses_registered_predicate():
    page = FakePage()
    ctx = ReadinessValidationContext(playwright_page=page)
    ctx.predicates["site_session_ready"] = lambda request, context: True
    check = PagePredicateCheck(
        PagePredicateCheckConfig(id="p", predicate="site_session_ready")
    )
    assert (await check.validate(None, ctx, _noop_notify)).ready is True


@run_async
async def test_page_predicate_check_unregistered_is_not_retryable():
    check = PagePredicateCheck(
        PagePredicateCheckConfig(id="p", predicate="missing_predicate")
    )
    result = await check.validate(
        None, ReadinessValidationContext(), _noop_notify
    )
    assert result.ready is False
    assert result.retryable is False


@run_async
async def test_listener_notifies_on_event():
    page = FakePage(cookies=[])
    ctx = ReadinessValidationContext(playwright_page=page)
    notified = []

    async def notify(check_id):
        notified.append(check_id)

    check = CookiePresentCheck(CookiePresentCheckConfig(id="c", cookie="cf_clearance"))
    await check.validate(None, ctx, notify)

    # Fire one of the installed Playwright listeners.
    handler = page.handlers["response"][0]
    handler()
    await asyncio.sleep(0)

    assert notified == ["c"]
