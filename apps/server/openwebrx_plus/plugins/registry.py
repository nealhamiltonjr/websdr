"""Decoder plugin registry — name → plugin class (ADR-003 + slice-76).

Built-ins register themselves at import of ``openwebrx_plus.plugins``;
external packages register via the ``openwebrx_plus.plugins`` entry-point
group (see docs/PLUGIN_SDK.md), loaded by :meth:`DecoderRegistry.discover`.
The registry is deliberately dumb about lifecycle — sessions own their
plugin instances, the supervisor (plugins/supervisor.py) accounts them.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, TypeVar

import structlog

from .base import DecoderManifest, DecoderPlugin

log = structlog.get_logger(__name__)

#: Entry-point group external decoder plugins register under (mirrors the
#: source registry's "openwebrx_plus.sources" group).
DECODER_ENTRY_POINT_GROUP = "openwebrx_plus.plugins"

P = TypeVar("P", bound=type[DecoderPlugin])


class DecoderRegistry:
    """Class-level registry of decoder plugin types."""

    _plugins: dict[str, type[DecoderPlugin]] = {}

    @classmethod
    def register(cls, plugin_cls: type[DecoderPlugin]) -> type[DecoderPlugin]:
        """Idempotent registration; returns the class for decorator use."""
        name = plugin_cls.manifest.name
        existing = cls._plugins.get(name)
        if existing is not None and existing is not plugin_cls:
            raise ValueError(
                f"decoder {name!r} already registered by {existing.__module__}"
            )
        cls._plugins[name] = plugin_cls
        return plugin_cls

    @classmethod
    def get(cls, name: str) -> type[DecoderPlugin] | None:
        return cls._plugins.get(name)

    @classmethod
    def create(cls, name: str) -> DecoderPlugin:
        plugin_cls = cls._plugins.get(name)
        if plugin_cls is None:
            raise KeyError(f"unknown decoder: {name!r}")
        return plugin_cls()

    @classmethod
    def manifests(cls) -> list[DecoderManifest]:
        return [p.manifest for p in cls._plugins.values()]

    @classmethod
    def unregister(cls, name: str) -> None:
        """Remove a registration (tests / future hot-unload)."""
        cls._plugins.pop(name, None)

    @classmethod
    def discover(cls, entry_points: Iterable[Any] | None = None) -> list[str]:
        """Load external decoder classes from entry points; return new names.

        ``entry_points`` defaults to importlib.metadata group
        ``openwebrx_plus.plugins``; tests pass fakes. A broken plugin
        (import error, wrong type, name clash) is logged and skipped —
        discovery must never kill startup.
        """
        if entry_points is None:
            try:
                import importlib.metadata as ilm

                entry_points = ilm.entry_points(group=DECODER_ENTRY_POINT_GROUP)
            except Exception:  # noqa: BLE001
                log.warning("decoder entry-point discovery failed", exc_info=True)
                return []
        loaded: list[str] = []
        for ep in entry_points:
            try:
                obj = ep.load()
            except Exception:  # noqa: BLE001
                log.warning("decoder plugin failed to load", entry_point=str(ep), exc_info=True)
                continue
            if not (isinstance(obj, type) and issubclass(obj, DecoderPlugin)):
                log.warning("decoder entry point is not a DecoderPlugin class", entry_point=str(ep))
                continue
            name = obj.manifest.name
            if name in cls._plugins:
                continue
            cls.register(obj)
            loaded.append(name)
            log.info("decoder plugin discovered", decoder=name)
        return loaded


decoder_registry = DecoderRegistry
