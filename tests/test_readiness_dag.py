"""Unit tests for the readiness DAG evaluator."""

import asyncio
from dataclasses import dataclass
from typing import Literal

import pytest

from scrapy.readiness import (
    EventDrivenReadinessCheck,
    ReadinessCheckConfig,
    ReadinessConfig,
    ReadinessRegistry,
    ReadinessResult,
    ReadinessValidationContext,
    RequestCompletedCheckConfig,
    register_check_config,
)
from scrapy.readiness.config import register_check_config as _reg  # noqa: F401
from scrapy.readiness.evaluator import ReadinessEvaluator


def run_async(coro_fn):
    def wrapper(*args, **kwargs):
        return asyncio.run(coro_fn(*args, **kwargs))

    wrapper.__name__ = coro_fn.__name__
    return wrapper


# --- test fixtures: a controllable gate check -----------------------------


class World:
    def __init__(self):
        self.gates: dict[str, bool] = {}
        self.order: list[str] = []
        self.notifiers: dict[str, object] = {}


@register_check_config
@dataclass
class GateCheckConfig(ReadinessCheckConfig):
    gate: str = ""
    fatal_when_closed: bool = False
    kind: Literal["test_gate"] = "test_gate"


class GateCheck(EventDrivenReadinessCheck):
    config_class = GateCheckConfig

    async def check_state(self, request, context):
        context.world.order.append(self.id)
        if context.world.gates.get(self.config.gate, False):
            return ReadinessResult.passed(f"gate {self.config.gate} open")
        return ReadinessResult.not_ready(
            f"gate {self.config.gate} closed",
            retryable=not self.config.fatal_when_closed,
            observed_state=False,
        )

    async def subscribe(self, request, context, notify_ready):
        context.world.notifiers[self.id] = notify_ready


def _registry():
    reg = ReadinessRegistry()
    reg.register(GateCheck)
    return reg


def _context():
    ctx = ReadinessValidationContext()
    ctx.world = World()
    return ctx


# --- tests ----------------------------------------------------------------


@run_async
async def test_initial_sweep_catches_preexisting_state():
    ctx = _context()
    ctx.world.gates.update({"g_cf": True, "g_child": True})
    config = ReadinessConfig(
        checks=[
            GateCheckConfig(id="cf", gate="g_cf"),
            GateCheckConfig(id="child", gate="g_child", depends_on=["cf"]),
        ]
    )
    evaluator = ReadinessEvaluator(config, _registry(), ctx)
    ready = await evaluator.evaluate()
    assert ready is True
    assert evaluator.resolved is True
    assert ctx.world.notifiers == {}  # nothing had to subscribe


@run_async
async def test_parent_must_pass_before_child_is_evaluated():
    ctx = _context()
    config = ReadinessConfig(
        checks=[
            GateCheckConfig(id="cf", gate="g_cf"),
            GateCheckConfig(id="child", gate="g_child", depends_on=["cf"]),
        ]
    )
    evaluator = ReadinessEvaluator(config, _registry(), ctx)

    ready = await evaluator.evaluate()
    assert ready is False
    # The child must not run while its dependency is unresolved.
    assert ctx.world.order == ["cf"]

    # Open both gates, then fire the dependency's notifier.
    ctx.world.gates.update({"g_cf": True, "g_child": True})
    await ctx.world.notifiers["cf"]("cf")

    assert evaluator.is_ready is True
    assert "child" in ctx.world.order


@run_async
async def test_callback_resolution_cascades_through_the_dag():
    ctx = _context()
    config = ReadinessConfig(
        checks=[
            GateCheckConfig(id="a", gate="g_a"),
            GateCheckConfig(id="b", gate="g_b", depends_on=["a"]),
            GateCheckConfig(id="c", gate="g_c", depends_on=["b"]),
        ]
    )
    evaluator = ReadinessEvaluator(config, _registry(), ctx)
    assert await evaluator.evaluate() is False

    ctx.world.gates["g_a"] = True
    await ctx.world.notifiers["a"]("a")
    assert evaluator.is_ready is False  # b still closed

    ctx.world.gates.update({"g_b": True, "g_c": True})
    await ctx.world.notifiers["b"]("b")
    assert evaluator.is_ready is True


@run_async
async def test_poll_resolves_without_events():
    ctx = _context()
    config = ReadinessConfig(checks=[GateCheckConfig(id="a", gate="g_a")])
    evaluator = ReadinessEvaluator(config, _registry(), ctx)
    assert await evaluator.evaluate() is False

    ctx.world.gates["g_a"] = True
    assert await evaluator.poll() is True


@run_async
async def test_fatal_check_reports_unrecoverable_failure():
    ctx = _context()
    config = ReadinessConfig(
        checks=[GateCheckConfig(id="a", gate="g_a", fatal_when_closed=True)]
    )
    evaluator = ReadinessEvaluator(config, _registry(), ctx)
    assert await evaluator.evaluate() is False
    assert evaluator.has_fatal() is True
    report = evaluator.not_ready_report()
    assert report[0]["id"] == "a"
    assert report[0]["retryable"] is False
    assert report[0]["observed_state"] is False


def test_cycle_is_rejected_during_compilation():
    config = ReadinessConfig(
        checks=[
            GateCheckConfig(id="a", gate="g", depends_on=["b"]),
            GateCheckConfig(id="b", gate="g", depends_on=["a"]),
        ]
    )
    with pytest.raises(ValueError, match="cycle"):
        ReadinessEvaluator(config, _registry(), _context())


def test_missing_dependency_is_rejected():
    with pytest.raises(ValueError, match="unknown check"):
        ReadinessConfig(checks=[GateCheckConfig(id="a", gate="g", depends_on=["ghost"])])


def test_duplicate_check_id_is_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        ReadinessConfig(
            checks=[
                GateCheckConfig(id="dup", gate="g"),
                GateCheckConfig(id="dup", gate="g"),
            ]
        )


@run_async
async def test_request_completed_check_unblocks_on_observed_completion():
    ctx = _context()
    config = ReadinessConfig(
        checks=[
            RequestCompletedCheckConfig(
                id="seed",
                request_reference="seed:bootstrap",
                success_states=["finished"],
            ),
            GateCheckConfig(id="api", gate="g_api", depends_on=["seed"]),
        ]
    )
    ctx.world.gates["g_api"] = True
    evaluator = ReadinessEvaluator(config, _registry(), ctx)
    assert await evaluator.evaluate() is False

    # The scheduler observes the referenced request completing.
    ctx.request_states["seed:bootstrap"] = "finished"
    assert await evaluator.notify("seed") is True


def test_config_state_roundtrip_preserves_check_types():
    config = ReadinessConfig(
        session="browser:default",
        checks=[
            RequestCompletedCheckConfig(
                id="seed", request_reference="seed:x", success_states=["finished"]
            ),
            GateCheckConfig(id="g", gate="open", depends_on=["seed"]),
        ],
        timeout=12.0,
    )
    restored = ReadinessConfig.from_state(config.to_state())
    assert isinstance(restored.checks[0], RequestCompletedCheckConfig)
    assert restored.checks[0].request_reference == "seed:x"
    assert isinstance(restored.checks[1], GateCheckConfig)
    assert restored.checks[1].gate == "open"
    assert restored.checks[1].depends_on == ["seed"]
    assert restored.timeout == 12.0
