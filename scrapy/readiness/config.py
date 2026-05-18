"""Request-declared readiness configuration.

Spiders attach a :class:`ReadinessConfig` to a request (via the Scrapy fork's
first-class ``request.readiness`` field). The whole object graph is a
structured, serializable model so it can round-trip through scheduler
persistence without losing type-specific information.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Literal, Optional

__all__ = [
    "ReadinessPolicy",
    "ReadinessCheckConfig",
    "CloudflareClearanceCheckConfig",
    "CookiePresentCheckConfig",
    "LocalStorageKeyPresentCheckConfig",
    "SessionStorageKeyPresentCheckConfig",
    "PagePredicateCheckConfig",
    "RequestCompletedCheckConfig",
    "ReadinessConfig",
    "register_check_config",
    "check_config_from_state",
]


# --------------------------------------------------------------------------
# Policy
# --------------------------------------------------------------------------

OnNotReady = Literal["wait", "reschedule", "fail_open", "fail_closed"]
OnTimeout = Literal["fail_open", "fail_closed", "reschedule"]


@dataclass
class ReadinessPolicy:
    """Behavior knobs applied when a request is not immediately ready."""

    on_not_ready: OnNotReady = "wait"
    on_timeout: OnTimeout = "fail_closed"
    allow_remediation: bool = False
    fallback_poll_interval: Optional[float] = None
    fallback_poll_max_interval: Optional[float] = None

    def to_state(self) -> dict[str, Any]:
        return {
            "on_not_ready": self.on_not_ready,
            "on_timeout": self.on_timeout,
            "allow_remediation": self.allow_remediation,
            "fallback_poll_interval": self.fallback_poll_interval,
            "fallback_poll_max_interval": self.fallback_poll_max_interval,
        }

    @classmethod
    def from_state(cls, value: dict[str, Any]) -> "ReadinessPolicy":
        return cls(
            on_not_ready=value.get("on_not_ready", "wait"),
            on_timeout=value.get("on_timeout", "fail_closed"),
            allow_remediation=value.get("allow_remediation", False),
            fallback_poll_interval=value.get("fallback_poll_interval"),
            fallback_poll_max_interval=value.get("fallback_poll_max_interval"),
        )


# --------------------------------------------------------------------------
# Check configs
# --------------------------------------------------------------------------

# Maps a stable ``kind`` discriminator to its concrete config dataclass.
_CHECK_CONFIG_TYPES: dict[str, type["ReadinessCheckConfig"]] = {}


def register_check_config(config_cls: type["ReadinessCheckConfig"]) -> type["ReadinessCheckConfig"]:
    """Register ``config_cls`` so :func:`check_config_from_state` can rebuild it.

    Usable as a class decorator. Custom scraper-defined check configs should
    register themselves the same way built-in ones do.
    """
    kind = config_cls.__dataclass_fields__["kind"].default  # type: ignore[attr-defined]
    if not isinstance(kind, str) or not kind:
        raise ValueError(f"{config_cls.__name__} must define a non-empty 'kind' default")
    _CHECK_CONFIG_TYPES[kind] = config_cls
    return config_cls


@dataclass
class ReadinessCheckConfig:
    """Base type for a single declared readiness requirement.

    Concrete checks are modeled as typed subclasses discriminated by ``kind``.
    """

    id: str
    depends_on: list[str] = field(default_factory=list)
    kind: str = "base"

    def to_state(self) -> dict[str, Any]:
        """Serialize this config to a plain dict, preserving ``kind``."""
        state: dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, list):
                value = list(value)
            state[f.name] = value
        return state

    @classmethod
    def from_state(cls, value: dict[str, Any]) -> "ReadinessCheckConfig":
        """Reconstruct the correct concrete config type from a serialized dict.

        Dispatches on the ``kind`` discriminator. When called on a concrete
        subclass directly, that subclass is used.
        """
        kind = value.get("kind", cls.__dataclass_fields__["kind"].default)
        target = cls if cls is not ReadinessCheckConfig else _CHECK_CONFIG_TYPES.get(kind, cls)
        if target is ReadinessCheckConfig and kind != "base":
            raise ValueError(f"unknown readiness check kind: {kind!r}")
        known = {f.name for f in fields(target)}
        kwargs = {k: v for k, v in value.items() if k in known and k != "kind"}
        return target(**kwargs)


@register_check_config
@dataclass
class CloudflareClearanceCheckConfig(ReadinessCheckConfig):
    """Require an established Cloudflare clearance for the browser context."""

    kind: Literal["cloudflare_clearance"] = "cloudflare_clearance"


@register_check_config
@dataclass
class CookiePresentCheckConfig(ReadinessCheckConfig):
    """Require a named cookie to be present in the browser context."""

    cookie: str = ""
    kind: Literal["cookie_present"] = "cookie_present"


@register_check_config
@dataclass
class LocalStorageKeyPresentCheckConfig(ReadinessCheckConfig):
    """Require a key to exist in the page's ``localStorage``."""

    key: str = ""
    kind: Literal["local_storage_key_present"] = "local_storage_key_present"


@register_check_config
@dataclass
class SessionStorageKeyPresentCheckConfig(ReadinessCheckConfig):
    """Require a key to exist in the page's ``sessionStorage``."""

    key: str = ""
    kind: Literal["session_storage_key_present"] = "session_storage_key_present"


@register_check_config
@dataclass
class PagePredicateCheckConfig(ReadinessCheckConfig):
    """Require a named, scraper-registered page predicate to evaluate truthy."""

    predicate: str = ""
    kind: Literal["page_predicate"] = "page_predicate"


@register_check_config
@dataclass
class RequestCompletedCheckConfig(ReadinessCheckConfig):
    """Require another scheduler-tracked request to reach a success state."""

    request_reference: str = ""
    success_states: list[str] = field(default_factory=lambda: ["finished"])
    kind: Literal["request_completed"] = "request_completed"


def check_config_from_state(value: dict[str, Any]) -> ReadinessCheckConfig:
    """Rebuild a concrete check config from its serialized dict form."""
    return ReadinessCheckConfig.from_state(value)


# --------------------------------------------------------------------------
# Top-level readiness config
# --------------------------------------------------------------------------


@dataclass
class ReadinessConfig:
    """The full readiness contract attached to a request.

    Exposed on the Scrapy fork as ``request.readiness``.
    """

    backend: str = "playwright"
    session: Optional[str] = None
    checks: list[ReadinessCheckConfig] = field(default_factory=list)
    timeout: Optional[float] = None
    policy: Optional[ReadinessPolicy] = None

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Raise :class:`ValueError` for structurally invalid configs.

        Cycles are detected later by the evaluator during DAG compilation;
        here we only catch the cheap structural mistakes.
        """
        seen: set[str] = set()
        for check in self.checks:
            if not check.id:
                raise ValueError("every readiness check must have a non-empty id")
            if check.id in seen:
                raise ValueError(f"duplicate readiness check id: {check.id!r}")
            seen.add(check.id)
        for check in self.checks:
            for dep in check.depends_on:
                if dep not in seen:
                    raise ValueError(
                        f"check {check.id!r} depends on unknown check {dep!r}"
                    )
                if dep == check.id:
                    raise ValueError(f"check {check.id!r} depends on itself")

    @property
    def effective_policy(self) -> ReadinessPolicy:
        """Return the configured policy, or a default one."""
        return self.policy or ReadinessPolicy()

    def to_state(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "session": self.session,
            "checks": [c.to_state() for c in self.checks],
            "timeout": self.timeout,
            "policy": self.policy.to_state() if self.policy else None,
        }

    @classmethod
    def from_state(cls, value: dict[str, Any]) -> "ReadinessConfig":
        policy = value.get("policy")
        return cls(
            backend=value.get("backend", "playwright"),
            session=value.get("session"),
            checks=[check_config_from_state(c) for c in value.get("checks", [])],
            timeout=value.get("timeout"),
            policy=ReadinessPolicy.from_state(policy) if policy else None,
        )
