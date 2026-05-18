"""Generic request readiness framework for Scrapy.

Some requests are safe to download as soon as they are scheduled; others
depend on shared browser/session/page state that may only materialize later.
This package lets a request declare readiness requirements that must be
satisfied before it is downloaded, evaluates them against runtime state, and
parks not-ready requests until their prerequisites resolve.

The model is generic: Playwright is only the first runtime used by concrete
checks. The configuration, evaluator, telemetry and scheduler integration are
runtime-agnostic.

Typical spider usage (with the Scrapy fork's first-class ``request.readiness``
field)::

    from scrapy.readiness import (
        ReadinessConfig,
        ReadinessPolicy,
        CloudflareClearanceCheckConfig,
        CookiePresentCheckConfig,
    )

    yield Request(
        url="https://api.example.com/v1/...",
        meta={"playwright": True},
        readiness=ReadinessConfig(
            session="browser:default",
            checks=[
                CloudflareClearanceCheckConfig(id="cf"),
                CookiePresentCheckConfig(
                    id="clearance", cookie="cf_clearance", depends_on=["cf"],
                ),
            ],
            timeout=30.0,
            policy=ReadinessPolicy(on_timeout="fail_closed"),
        ),
    )
"""

from .checks import (
    CloudflareClearanceCheck,
    CookiePresentCheck,
    EventDrivenReadinessCheck,
    ImmediateReadinessCheck,
    LocalStorageKeyPresentCheck,
    PagePredicateCheck,
    PlaywrightNetworkReadinessCheck,
    ReadinessCheck,
    ReadinessValidationContext,
    RequestCompletedCheck,
    RequestDependencyReadinessCheck,
    SessionStorageKeyPresentCheck,
)
from .config import (
    CloudflareClearanceCheckConfig,
    CookiePresentCheckConfig,
    LocalStorageKeyPresentCheckConfig,
    PagePredicateCheckConfig,
    ReadinessCheckConfig,
    ReadinessConfig,
    ReadinessPolicy,
    RequestCompletedCheckConfig,
    SessionStorageKeyPresentCheckConfig,
    check_config_from_state,
    register_check_config,
)
from .coordinator import ReadinessCoordinator, ReadinessEntry
from .evaluator import ReadinessEvaluator
from .integration import ReadinessSchedulerMixin, SchedulerReadinessSupport
from .models import ReadinessEvent, ReadinessResult, ReadinessSnapshot
from .registry import ReadinessRegistry

__all__ = [
    # configuration
    "ReadinessConfig",
    "ReadinessPolicy",
    "ReadinessCheckConfig",
    "CloudflareClearanceCheckConfig",
    "CookiePresentCheckConfig",
    "LocalStorageKeyPresentCheckConfig",
    "SessionStorageKeyPresentCheckConfig",
    "PagePredicateCheckConfig",
    "RequestCompletedCheckConfig",
    "register_check_config",
    "check_config_from_state",
    # data models
    "ReadinessResult",
    "ReadinessEvent",
    "ReadinessSnapshot",
    # checks
    "ReadinessCheck",
    "ReadinessValidationContext",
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
    # engine
    "ReadinessRegistry",
    "ReadinessEvaluator",
    "ReadinessCoordinator",
    "ReadinessEntry",
    "SchedulerReadinessSupport",
    "ReadinessSchedulerMixin",
]
