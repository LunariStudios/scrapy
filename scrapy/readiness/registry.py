"""Registry mapping check ``kind`` discriminators to check implementations."""

from __future__ import annotations

from dataclasses import fields
from typing import Any

from .checks import BUILTIN_CHECKS, ReadinessCheck
from .config import ReadinessCheckConfig

__all__ = ["ReadinessRegistry"]


def _kind_of(check_cls: type[ReadinessCheck]) -> str:
    """Derive the ``kind`` discriminator a check class consumes."""
    config_cls = check_cls.config_class
    try:
        kind = config_cls.__dataclass_fields__["kind"].default  # type: ignore[attr-defined]
    except (AttributeError, KeyError):
        kind = None
    if not isinstance(kind, str) or not kind:
        raise ValueError(
            f"{check_cls.__name__}.config_class must declare a 'kind' default"
        )
    return kind


class ReadinessRegistry:
    """Resolves a :class:`ReadinessCheckConfig` to a runnable check instance.

    Built-in checks are registered by default. Scrapers add custom checks via
    :meth:`register` or the ``SCRAPY_READINESS_CHECKS`` setting.
    """

    def __init__(self) -> None:
        self._by_kind: dict[str, type[ReadinessCheck]] = dict(BUILTIN_CHECKS)

    @classmethod
    def from_settings(cls, settings: Any) -> "ReadinessRegistry":
        """Build a registry, layering ``SCRAPY_READINESS_CHECKS`` over built-ins.

        The setting maps a dotted import path to a priority (priority is kept
        for ordering parity with other Scrapy component dicts; resolution here
        is keyed purely by ``kind``).
        """
        registry = cls()
        if settings is None:
            return registry
        try:
            from scrapy.utils.misc import load_object
        except Exception:  # noqa: BLE001 - keep registry usable outside Scrapy
            return registry
        configured = settings.getdict("SCRAPY_READINESS_CHECKS") if hasattr(
            settings, "getdict"
        ) else dict(settings.get("SCRAPY_READINESS_CHECKS", {}) or {})
        for path in sorted(configured, key=lambda p: configured[p]):
            check_cls = load_object(path)
            registry.register(check_cls)
        return registry

    def register(self, check_cls: type[ReadinessCheck], kind: str | None = None) -> None:
        """Register ``check_cls`` under ``kind`` (derived from its config if omitted)."""
        if not (isinstance(check_cls, type) and issubclass(check_cls, ReadinessCheck)):
            raise TypeError(f"{check_cls!r} is not a ReadinessCheck subclass")
        self._by_kind[kind or _kind_of(check_cls)] = check_cls

    def supports(self, kind: str) -> bool:
        return kind in self._by_kind

    def kinds(self) -> list[str]:
        return sorted(self._by_kind)

    def create(self, config: ReadinessCheckConfig) -> ReadinessCheck:
        """Instantiate the check that handles ``config``."""
        check_cls = self._by_kind.get(config.kind)
        if check_cls is None:
            raise ValueError(
                f"no readiness check registered for kind {config.kind!r}; "
                f"known kinds: {self.kinds()}"
            )
        check = check_cls(config)
        _assert_config_compatible(check_cls, config)
        return check


def _assert_config_compatible(
    check_cls: type[ReadinessCheck], config: ReadinessCheckConfig
) -> None:
    """Warn early if a check is handed a config missing its expected fields."""
    expected = check_cls.config_class
    if isinstance(config, expected):
        return
    required = {f.name for f in fields(expected)}
    present = {f.name for f in fields(type(config))}
    missing = required - present
    if missing:
        raise ValueError(
            f"{check_cls.__name__} expects {expected.__name__} fields; "
            f"config {config.id!r} is missing {sorted(missing)}"
        )
