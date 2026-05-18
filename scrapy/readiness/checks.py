"""Readiness check runtime contract and built-in checks.

A :class:`ReadinessCheck` is responsible for both *validating* its condition
against current state and, when not yet satisfied, *subscribing* to whatever
future events can make it ready. Checks notify the coordinator through the
``notify_ready`` callback handed to :meth:`ReadinessCheck.validate`.
"""

from __future__ import annotations

import abc
import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Optional

from .config import (
    CloudflareClearanceCheckConfig,
    CookiePresentCheckConfig,
    LocalStorageKeyPresentCheckConfig,
    PagePredicateCheckConfig,
    ReadinessCheckConfig,
    RequestCompletedCheckConfig,
    SessionStorageKeyPresentCheckConfig,
)
from .models import ReadinessResult

__all__ = [
    "ReadinessValidationContext",
    "ReadinessCheck",
    "ImmediateReadinessCheck",
    "EventDrivenReadinessCheck",
    "PlaywrightNetworkReadinessCheck",
    "RequestDependencyReadinessCheck",
    "CloudflareClearanceCheck",
    "CookiePresentCheck",
    "LocalStorageKeyPresentCheck",
    "SessionStorageKeyPresentCheck",
    "PagePredicateCheck",
    "RequestCompletedCheck",
    "BUILTIN_CHECKS",
]

NotifyReady = Callable[[str], Awaitable[None]]


# --------------------------------------------------------------------------
# Validation context
# --------------------------------------------------------------------------


@dataclass
class ReadinessValidationContext:
    """Runtime handles a concrete check needs to validate and attach listeners.

    The context is generic: Playwright is only the first runtime. Checks that
    need a handle they were not given should return a retryable not-ready
    result rather than raising.
    """

    scheduler: Any = None
    crawler: Any = None
    session_key: Optional[str] = None
    playwright_page: Any = None
    playwright_context: Any = None
    # Optional callable returning a dict of fresh runtime handles
    # (``{"page": ..., "context": ...}``). Used to (re)resolve Playwright
    # handles that may only materialize after the request was parked.
    runtime_provider: Optional[Callable[[], dict[str, Any]]] = None
    # Named, scraper-registered page predicates: name -> callable(request, context).
    predicates: dict[str, Callable[..., Any]] = field(default_factory=dict)
    # Scheduler-observed request lifecycle states: reference -> state name.
    request_states: dict[str, str] = field(default_factory=dict)
    _cleanups: list[Callable[[], Any]] = field(default_factory=list, repr=False)

    def resolve_runtime(self) -> None:
        """Refresh Playwright handles from :attr:`runtime_provider`, if set.

        Existing handles are only replaced when the provider yields a
        non-``None`` value, so a handle that appeared once is not lost.
        """
        if self.runtime_provider is None:
            return
        try:
            handles = self.runtime_provider() or {}
        except Exception:  # noqa: BLE001 - a failing provider just means "not yet"
            return
        if handles.get("page") is not None:
            self.playwright_page = handles["page"]
        if handles.get("context") is not None:
            self.playwright_context = handles["context"]

    def register_cleanup(self, callback: Callable[[], Any]) -> None:
        """Register a callback to run when the owning request resolves."""
        self._cleanups.append(callback)

    async def run_cleanups(self) -> None:
        """Run and clear all registered cleanup callbacks."""
        while self._cleanups:
            callback = self._cleanups.pop()
            try:
                result = callback()
                if inspect.isawaitable(result):
                    await result
            except Exception:  # noqa: BLE001 - cleanup must not raise
                pass


# --------------------------------------------------------------------------
# Check base + families
# --------------------------------------------------------------------------


class ReadinessCheck(abc.ABC):
    """Base class for a single readiness check instance."""

    #: The config dataclass this check consumes; set by concrete subclasses.
    config_class: type[ReadinessCheckConfig] = ReadinessCheckConfig

    def __init__(self, config: ReadinessCheckConfig) -> None:
        self.config = config
        self.id = config.id
        self._cleanups: list[Callable[[], Any]] = []

    @abc.abstractmethod
    async def validate(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> ReadinessResult:
        """Inspect current state and, if not ready, install listeners."""

    async def revalidate(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> ReadinessResult:
        """Re-evaluate after a notification, without re-installing listeners.

        The default conservatively delegates to :meth:`validate`; checks that
        can re-check state cheaply override this to avoid duplicate listeners.
        """
        return await self.validate(request, context, notify_ready)

    async def cleanup(self) -> None:
        """Unregister every listener this check installed."""
        while self._cleanups:
            callback = self._cleanups.pop()
            try:
                result = callback()
                if inspect.isawaitable(result):
                    await result
            except Exception:  # noqa: BLE001 - cleanup must not raise
                pass

    def _add_cleanup(self, callback: Callable[[], Any]) -> None:
        self._cleanups.append(callback)


class ImmediateReadinessCheck(ReadinessCheck):
    """A check that resolves purely from current state, with no subscription."""

    @abc.abstractmethod
    async def check_state(
        self, request: Any, context: ReadinessValidationContext
    ) -> ReadinessResult:
        """Return the current readiness verdict from observable state."""

    async def validate(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> ReadinessResult:
        return await self.check_state(request, context)

    async def revalidate(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> ReadinessResult:
        # Listeners (if any) were installed by the first validate() call.
        return await self.check_state(request, context)


class EventDrivenReadinessCheck(ImmediateReadinessCheck):
    """A check that validates from state and subscribes when not yet ready."""

    async def validate(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> ReadinessResult:
        result = await self.check_state(request, context)
        if not result.ready and result.retryable:
            await self.subscribe(request, context, notify_ready)
        return result

    async def subscribe(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> None:
        """Install listeners that call ``notify_ready(self.id)`` on change.

        The default implementation installs nothing; the check then relies on
        the evaluator's bounded fallback polling (when the policy allows it).
        """


class PlaywrightNetworkReadinessCheck(EventDrivenReadinessCheck):
    """A check driven by Playwright browser/network events.

    When not yet satisfied, it subscribes directly to page request/response
    events rather than relying on page-injected JavaScript hooks.
    """

    #: Playwright page events that may signal the condition became true.
    revalidation_events: tuple[str, ...] = ("response", "requestfinished", "framenavigated")

    async def subscribe(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> None:
        page = context.playwright_page
        if page is None or not hasattr(page, "on"):
            return

        def _on_event(*_args: Any, **_kwargs: Any) -> None:
            _schedule(notify_ready(self.id))

        for event in self.revalidation_events:
            try:
                page.on(event, _on_event)
            except Exception:  # noqa: BLE001 - unsupported event names are skipped
                continue
            self._add_cleanup(lambda e=event: _safe_remove(page, e, _on_event))


class RequestDependencyReadinessCheck(EventDrivenReadinessCheck):
    """A check driven by scheduler-observed request lifecycle state."""

    async def subscribe(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> None:
        scheduler = context.scheduler
        register = getattr(scheduler, "register_readiness_completion_listener", None)
        if register is None:
            return

        def _on_completion(*_args: Any, **_kwargs: Any) -> None:
            _schedule(notify_ready(self.id))

        try:
            register(_on_completion)
        except Exception:  # noqa: BLE001
            return
        unregister = getattr(scheduler, "unregister_readiness_completion_listener", None)
        if unregister is not None:
            self._add_cleanup(lambda: unregister(_on_completion))


# --------------------------------------------------------------------------
# Built-in checks
# --------------------------------------------------------------------------


class CookiePresentCheck(PlaywrightNetworkReadinessCheck):
    """Require a named cookie to be present in the browser context."""

    config_class = CookiePresentCheckConfig

    async def check_state(
        self, request: Any, context: ReadinessValidationContext
    ) -> ReadinessResult:
        cookie_name = getattr(self.config, "cookie", "")
        if not cookie_name:
            return ReadinessResult.not_ready(
                "cookie_present check has no cookie name configured",
                retryable=False,
            )
        cookies = await _read_cookies(context)
        if cookies is None:
            return ReadinessResult.not_ready(
                "no playwright context available to read cookies",
                observed_state=None,
            )
        names = {c.get("name") for c in cookies}
        if cookie_name in names:
            return ReadinessResult.passed(
                f"cookie {cookie_name!r} present", cookie=cookie_name
            )
        return ReadinessResult.not_ready(
            f"cookie {cookie_name!r} not present",
            observed_state=sorted(n for n in names if n),
            cookie=cookie_name,
        )


class CloudflareClearanceCheck(PlaywrightNetworkReadinessCheck):
    """Require an established Cloudflare clearance for the browser context."""

    config_class = CloudflareClearanceCheckConfig
    clearance_cookie = "cf_clearance"

    async def check_state(
        self, request: Any, context: ReadinessValidationContext
    ) -> ReadinessResult:
        cookies = await _read_cookies(context)
        if cookies is None:
            return ReadinessResult.not_ready(
                "no playwright context available to verify cloudflare clearance"
            )
        names = {c.get("name") for c in cookies}
        if self.clearance_cookie in names:
            return ReadinessResult.passed(
                "cloudflare clearance established", cookie=self.clearance_cookie
            )
        return ReadinessResult.not_ready(
            "cloudflare clearance cookie missing",
            observed_state=sorted(n for n in names if n),
        )


class LocalStorageKeyPresentCheck(EventDrivenReadinessCheck):
    """Require a key to exist in the page's ``localStorage``."""

    config_class = LocalStorageKeyPresentCheckConfig
    _store = "localStorage"

    async def check_state(
        self, request: Any, context: ReadinessValidationContext
    ) -> ReadinessResult:
        key = getattr(self.config, "key", "")
        if not key:
            return ReadinessResult.not_ready(
                f"{self._store} check has no key configured", retryable=False
            )
        page = context.playwright_page
        if page is None or not hasattr(page, "evaluate"):
            return ReadinessResult.not_ready(
                f"no playwright page available to read {self._store}"
            )
        try:
            present = await page.evaluate(
                f"(k) => window.{self._store}.getItem(k) !== null", key
            )
        except Exception as exc:  # noqa: BLE001
            return ReadinessResult.not_ready(
                f"failed to read {self._store}: {exc}", observed_state=str(exc)
            )
        if present:
            return ReadinessResult.passed(
                f"{self._store} key {key!r} present", key=key, store=self._store
            )
        return ReadinessResult.not_ready(
            f"{self._store} key {key!r} not present", key=key, store=self._store
        )

    async def subscribe(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> None:
        # Storage has no direct event; use navigation/load as revalidation hints.
        page = context.playwright_page
        if page is None or not hasattr(page, "on"):
            return

        def _on_event(*_args: Any, **_kwargs: Any) -> None:
            _schedule(notify_ready(self.id))

        for event in ("framenavigated", "load", "domcontentloaded"):
            try:
                page.on(event, _on_event)
            except Exception:  # noqa: BLE001
                continue
            self._add_cleanup(lambda e=event: _safe_remove(page, e, _on_event))


class SessionStorageKeyPresentCheck(LocalStorageKeyPresentCheck):
    """Require a key to exist in the page's ``sessionStorage``."""

    config_class = SessionStorageKeyPresentCheckConfig
    _store = "sessionStorage"


class PagePredicateCheck(EventDrivenReadinessCheck):
    """Require a named, scraper-registered page predicate to evaluate truthy."""

    config_class = PagePredicateCheckConfig

    async def check_state(
        self, request: Any, context: ReadinessValidationContext
    ) -> ReadinessResult:
        name = getattr(self.config, "predicate", "")
        if not name:
            return ReadinessResult.not_ready(
                "page_predicate check has no predicate name configured",
                retryable=False,
            )
        predicate = context.predicates.get(name)
        if predicate is None:
            return ReadinessResult.not_ready(
                f"page predicate {name!r} is not registered",
                retryable=False,
                predicate=name,
            )
        try:
            outcome = predicate(request, context)
            if inspect.isawaitable(outcome):
                outcome = await outcome
        except Exception as exc:  # noqa: BLE001
            return ReadinessResult.not_ready(
                f"page predicate {name!r} raised: {exc}",
                predicate=name,
                observed_state=str(exc),
            )
        if outcome:
            return ReadinessResult.passed(
                f"page predicate {name!r} satisfied", predicate=name
            )
        return ReadinessResult.not_ready(
            f"page predicate {name!r} not satisfied",
            predicate=name,
            observed_state=outcome,
        )

    async def subscribe(
        self,
        request: Any,
        context: ReadinessValidationContext,
        notify_ready: NotifyReady,
    ) -> None:
        page = context.playwright_page
        if page is None or not hasattr(page, "on"):
            return

        def _on_event(*_args: Any, **_kwargs: Any) -> None:
            _schedule(notify_ready(self.id))

        for event in ("response", "framenavigated", "load"):
            try:
                page.on(event, _on_event)
            except Exception:  # noqa: BLE001
                continue
            self._add_cleanup(lambda e=event: _safe_remove(page, e, _on_event))


class RequestCompletedCheck(RequestDependencyReadinessCheck):
    """Require another scheduler-tracked request to reach a success state."""

    config_class = RequestCompletedCheckConfig

    async def check_state(
        self, request: Any, context: ReadinessValidationContext
    ) -> ReadinessResult:
        reference = getattr(self.config, "request_reference", "")
        success_states = list(getattr(self.config, "success_states", ["finished"]))
        if not reference:
            return ReadinessResult.not_ready(
                "request_completed check has no request_reference configured",
                retryable=False,
            )
        state = context.request_states.get(reference)
        if state is None:
            return ReadinessResult.not_ready(
                f"referenced request {reference!r} has not completed yet",
                reference=reference,
            )
        if state in success_states:
            return ReadinessResult.passed(
                f"referenced request {reference!r} reached {state!r}",
                reference=reference,
                state=state,
            )
        return ReadinessResult.not_ready(
            f"referenced request {reference!r} ended in {state!r}",
            retryable=False,
            reference=reference,
            observed_state=state,
        )


#: Built-in check classes keyed by their config ``kind`` discriminator.
BUILTIN_CHECKS: dict[str, type[ReadinessCheck]] = {
    "cloudflare_clearance": CloudflareClearanceCheck,
    "cookie_present": CookiePresentCheck,
    "local_storage_key_present": LocalStorageKeyPresentCheck,
    "session_storage_key_present": SessionStorageKeyPresentCheck,
    "page_predicate": PagePredicateCheck,
    "request_completed": RequestCompletedCheck,
}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


async def _read_cookies(context: ReadinessValidationContext) -> Optional[list[dict[str, Any]]]:
    """Read cookies from the Playwright context, awaiting if necessary."""
    pw_ctx = context.playwright_context
    if pw_ctx is None and context.playwright_page is not None:
        pw_ctx = getattr(context.playwright_page, "context", None)
    if pw_ctx is None or not hasattr(pw_ctx, "cookies"):
        return None
    try:
        cookies = pw_ctx.cookies()
        if inspect.isawaitable(cookies):
            cookies = await cookies
    except Exception:  # noqa: BLE001
        return None
    return list(cookies or [])


def _schedule(awaitable: Awaitable[Any]) -> None:
    """Schedule ``awaitable`` on the running loop from a sync event handler."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No running loop (e.g. a synchronous test handler); run to completion.
        asyncio.new_event_loop().run_until_complete(awaitable)  # pragma: no cover
        return
    loop.create_task(awaitable)


def _safe_remove(page: Any, event: str, handler: Callable[..., Any]) -> None:
    """Best-effort removal of a Playwright event handler."""
    remover = getattr(page, "remove_listener", None)
    if remover is None:
        return
    try:
        remover(event, handler)
    except Exception:  # noqa: BLE001
        pass
