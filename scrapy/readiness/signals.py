"""Signal objects emitted by the readiness framework.

Connect to these through ``crawler.signals.connect(handler, signal)`` to
observe readiness lifecycle events. The handler receives the originating
:class:`~scrapy.readiness.models.ReadinessEvent` as the ``event`` kwarg.
"""

from __future__ import annotations

__all__ = [
    "readiness_request_parked",
    "readiness_request_resumed",
    "readiness_check_evaluated",
    "readiness_check_passed",
    "readiness_check_failed",
    "readiness_request_ready",
    "readiness_timeout",
    "readiness_remediation_started",
    "readiness_remediation_completed",
    "readiness_remediation_failed",
    "SIGNALS_BY_EVENT_NAME",
]

readiness_request_parked = object()
readiness_request_resumed = object()
readiness_check_evaluated = object()
readiness_check_passed = object()
readiness_check_failed = object()
readiness_request_ready = object()
readiness_timeout = object()
readiness_remediation_started = object()
readiness_remediation_completed = object()
readiness_remediation_failed = object()

#: Maps a :class:`ReadinessEvent` ``name`` to its signal object.
SIGNALS_BY_EVENT_NAME = {
    "readiness_request_parked": readiness_request_parked,
    "readiness_request_resumed": readiness_request_resumed,
    "readiness_check_evaluated": readiness_check_evaluated,
    "readiness_check_passed": readiness_check_passed,
    "readiness_check_failed": readiness_check_failed,
    "readiness_request_ready": readiness_request_ready,
    "readiness_timeout": readiness_timeout,
    "readiness_remediation_started": readiness_remediation_started,
    "readiness_remediation_completed": readiness_remediation_completed,
    "readiness_remediation_failed": readiness_remediation_failed,
}
