"""Normalized data models produced by readiness evaluation.

These keep logging, metrics, and debugging consistent across every check.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

__all__ = [
    "ReadinessResult",
    "ReadinessEvent",
    "ReadinessSnapshot",
]


@dataclass
class ReadinessResult:
    """The normalized outcome of a single check execution.

    Every :class:`~scrapy.readiness.checks.ReadinessCheck` returns one of these
    so telemetry and the evaluator can treat all checks uniformly.
    """

    ready: bool
    reason: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    observed_state: Any = None
    retryable: bool = True
    next_retry_at: Optional[float] = None

    @classmethod
    def passed(cls, reason: str = "ok", **details: Any) -> "ReadinessResult":
        """Convenience constructor for a satisfied check."""
        return cls(ready=True, reason=reason, details=dict(details))

    @classmethod
    def not_ready(
        cls,
        reason: str,
        *,
        retryable: bool = True,
        observed_state: Any = None,
        **details: Any,
    ) -> "ReadinessResult":
        """Convenience constructor for an unsatisfied check."""
        return cls(
            ready=False,
            reason=reason,
            retryable=retryable,
            observed_state=observed_state,
            details=dict(details),
        )

    def to_state(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "reason": self.reason,
            "details": dict(self.details),
            "observed_state": self.observed_state,
            "retryable": self.retryable,
            "next_retry_at": self.next_retry_at,
        }


@dataclass
class ReadinessEvent:
    """A structured readiness lifecycle event for signals/telemetry."""

    name: str
    backend: str
    session_key: str
    timestamp: float = field(default_factory=time.time)
    payload: dict[str, Any] = field(default_factory=dict)
    request_id: Optional[str] = None

    def to_state(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "backend": self.backend,
            "session_key": self.session_key,
            "timestamp": self.timestamp,
            "payload": dict(self.payload),
            "request_id": self.request_id,
        }


@dataclass
class ReadinessSnapshot:
    """A point-in-time view of observed session state for a backend."""

    backend: str
    session_key: str
    values: dict[str, Any] = field(default_factory=dict)

    def to_state(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "session_key": self.session_key,
            "values": dict(self.values),
        }
