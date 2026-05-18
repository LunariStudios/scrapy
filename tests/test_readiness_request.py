"""Tests for the first-class ``Request.readiness`` field on the Scrapy fork."""

from scrapy import Request
from scrapy.readiness import (
    CloudflareClearanceCheckConfig,
    CookiePresentCheckConfig,
    ReadinessConfig,
    ReadinessPolicy,
    RequestCompletedCheckConfig,
)
from scrapy.utils.request import request_from_dict


def _config():
    return ReadinessConfig(
        session="browser:default",
        timeout=30.0,
        checks=[
            CloudflareClearanceCheckConfig(id="cf"),
            CookiePresentCheckConfig(
                id="clearance", cookie="cf_clearance", depends_on=["cf"]
            ),
            RequestCompletedCheckConfig(
                id="seed", request_reference="seed:bootstrap", depends_on=["cf"]
            ),
        ],
        policy=ReadinessPolicy(on_not_ready="wait", on_timeout="fail_closed"),
    )


def test_request_without_readiness_defaults_to_none():
    request = Request("https://example.com")
    assert request.readiness is None
    assert request.to_dict()["readiness"] is None


def test_request_accepts_readiness_config():
    config = _config()
    request = Request("https://example.com", readiness=config)
    assert isinstance(request.readiness, ReadinessConfig)
    # Stored as an independent copy so mutation never leaks across requests.
    assert request.readiness is not config
    config.checks.clear()
    assert len(request.readiness.checks) == 3


def test_replace_and_copy_carry_readiness():
    request = Request("https://example.com", readiness=_config())
    replaced = request.replace(priority=10)
    assert isinstance(replaced.readiness, ReadinessConfig)
    assert replaced.readiness is not request.readiness
    assert replaced.priority == 10

    copied = request.copy()
    assert isinstance(copied.readiness, ReadinessConfig)
    assert copied.readiness is not request.readiness


def test_to_dict_serializes_readiness_to_plain_dict():
    request = Request("https://example.com", readiness=_config())
    d = request.to_dict()
    assert isinstance(d["readiness"], dict)
    assert isinstance(d["readiness"]["checks"], list)
    assert all(isinstance(c, dict) for c in d["readiness"]["checks"])


def test_request_from_dict_roundtrips_readiness_with_types():
    request = Request("https://example.com", readiness=_config())
    restored = request_from_dict(request.to_dict())
    assert isinstance(restored.readiness, ReadinessConfig)
    assert restored.readiness.session == "browser:default"
    assert restored.readiness.timeout == 30.0
    kinds = [type(c).__name__ for c in restored.readiness.checks]
    assert kinds == [
        "CloudflareClearanceCheckConfig",
        "CookiePresentCheckConfig",
        "RequestCompletedCheckConfig",
    ]
    assert restored.readiness.checks[1].cookie == "cf_clearance"
    assert restored.readiness.checks[1].depends_on == ["cf"]
    assert restored.readiness.policy.on_timeout == "fail_closed"


def test_readiness_accepts_serialized_dict_in_constructor():
    serialized = _config().to_state()
    request = Request("https://example.com", readiness=serialized)
    assert isinstance(request.readiness, ReadinessConfig)
    assert len(request.readiness.checks) == 3
