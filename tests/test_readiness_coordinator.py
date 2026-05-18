"""Unit tests for the ReadinessCoordinator helper."""

import asyncio
from dataclasses import dataclass
from typing import Literal

from scrapy.readiness import (
    EventDrivenReadinessCheck,
    ReadinessCheckConfig,
    ReadinessConfig,
    ReadinessCoordinator,
    ReadinessRegistry,
    ReadinessResult,
    ReadinessValidationContext,
    register_check_config,
)


def run_async(coro_fn):
    def wrapper(*args, **kwargs):
        return asyncio.run(coro_fn(*args, **kwargs))

    wrapper.__name__ = coro_fn.__name__
    return wrapper


@register_check_config
@dataclass
class CoordGateConfig(ReadinessCheckConfig):
    gate: str = ""
    kind: Literal["coord_gate"] = "coord_gate"


class CoordGateCheck(EventDrivenReadinessCheck):
    config_class = CoordGateConfig
    cleaned_up = False

    async def check_state(self, request, context):
        if context.gates.get(self.config.gate, False):
            return ReadinessResult.passed("open")
        return ReadinessResult.not_ready("closed")

    async def subscribe(self, request, context, notify_ready):
        context.notifiers[self.id] = notify_ready

    async def cleanup(self):
        type(self).cleaned_up = True
        await super().cleanup()


def _registry():
    reg = ReadinessRegistry()
    reg.register(CoordGateCheck)
    return reg


def _context(gates=None):
    ctx = ReadinessValidationContext(session_key="browser:default")
    ctx.gates = dict(gates or {})
    ctx.notifiers = {}
    return ctx


@run_async
async def test_ready_request_is_not_parked():
    coordinator = ReadinessCoordinator(_registry())
    config = ReadinessConfig(checks=[CoordGateConfig(id="a", gate="g")])
    entry = await coordinator.track("req", config, _context({"g": True}))
    assert entry.is_ready is True
    assert entry.parked is False
    assert coordinator.parked_count == 0


@run_async
async def test_not_ready_request_is_parked_by_session():
    coordinator = ReadinessCoordinator(_registry())
    config = ReadinessConfig(
        session="browser:default", checks=[CoordGateConfig(id="a", gate="g")]
    )
    entry = await coordinator.track("req", config, _context())
    assert entry.parked is True
    assert entry.state == "pending"
    assert coordinator.parked_count == 1
    assert coordinator.session_entries("browser:default") == [entry]
    assert coordinator.stats["readiness/parked_count"] == 1


@run_async
async def test_parked_request_is_resumed_when_checks_resolve():
    resumed = []
    coordinator = ReadinessCoordinator(
        _registry(), on_ready=lambda e: resumed.append(e)
    )
    ctx = _context()
    config = ReadinessConfig(
        session="browser:default", checks=[CoordGateConfig(id="a", gate="g")]
    )
    entry = await coordinator.track("req", config, ctx)
    assert entry.parked is True

    # External state changes and the check's listener fires.
    ctx.gates["g"] = True
    await ctx.notifiers["a"]("a")
    await asyncio.sleep(0)  # let the scheduled _resume task run

    assert entry.state == "ready"
    assert resumed == [entry]
    assert coordinator.parked_count == 0
    assert coordinator.stats["readiness/resumed_count"] == 1


@run_async
async def test_timeout_invokes_on_timeout_with_diagnostics():
    timed_out = []
    coordinator = ReadinessCoordinator(
        _registry(), on_timeout=lambda e: timed_out.append(e)
    )
    config = ReadinessConfig(
        session="browser:default",
        timeout=0.05,
        checks=[CoordGateConfig(id="a", gate="g")],
    )
    entry = await coordinator.track("req", config, _context())
    assert entry.parked is True

    await asyncio.sleep(0.1)

    assert entry.state == "timed_out"
    assert timed_out == [entry]
    assert coordinator.stats["readiness/timeout_count"] == 1
    report = entry.evaluator.not_ready_report()
    assert report[0]["id"] == "a"


@run_async
async def test_notify_session_repolls_parked_entries():
    coordinator = ReadinessCoordinator(_registry())
    ctx = _context()
    config = ReadinessConfig(
        session="browser:default", checks=[CoordGateConfig(id="a", gate="g")]
    )
    entry = await coordinator.track("req", config, ctx)
    assert entry.parked is True

    ctx.gates["g"] = True
    await coordinator.notify_session("browser:default")
    await asyncio.sleep(0)

    assert entry.state == "ready"
    assert coordinator.parked_count == 0


@run_async
async def test_emitted_events_cover_park_and_resume():
    events = []
    coordinator = ReadinessCoordinator(_registry(), emit=events.append)
    ctx = _context()
    config = ReadinessConfig(
        session="browser:default", checks=[CoordGateConfig(id="a", gate="g")]
    )
    await coordinator.track("req", config, ctx)
    ctx.gates["g"] = True
    await ctx.notifiers["a"]("a")
    await asyncio.sleep(0)

    names = {e.name for e in events}
    assert "readiness_request_parked" in names
    assert "readiness_request_resumed" in names
    assert "readiness_check_passed" in names
