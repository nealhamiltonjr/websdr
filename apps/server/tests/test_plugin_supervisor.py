"""Plugin supervisor + discovery + catalog tests (slice-76, SDK v1)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, ClassVar

import numpy as np
import pytest
from fastapi.testclient import TestClient

from openwebrx_plus.api.rest import create_app
from openwebrx_plus.config import Settings
from openwebrx_plus.plugins.base import DecoderManifest, DecoderPlugin
from openwebrx_plus.plugins.registry import decoder_registry
from openwebrx_plus.plugins.supervisor import PluginSupervisor, get_supervisor
from openwebrx_plus.sessions import create_session, destroy_session


@pytest.fixture(autouse=True)
def _reset_supervisor():
    get_supervisor().reset()
    yield
    get_supervisor().reset()
    decoder_registry.unregister("toy")
    decoder_registry.unregister("toy-crash")


class ToyDecoder(DecoderPlugin):
    manifest: ClassVar[DecoderManifest] = DecoderManifest(
        name="toy",
        version="0.1.0",
        label="Toy",
        tap_point="rf_band",
        description="test double",
    )

    def feed_iq(self, iq: np.ndarray) -> list[dict[str, Any]]:
        return [{"kind": "frame"}]


class ToyCrashingDecoder(DecoderPlugin):
    manifest: ClassVar[DecoderManifest] = DecoderManifest(
        name="toy-crash",
        version="0.1.0",
        label="Toy Crash",
        tap_point="rf_band",
        description="always raises in feed_iq",
    )

    def feed_iq(self, iq: np.ndarray) -> list[dict[str, Any]]:
        raise RuntimeError("synthetic decoder failure")


def test_supervisor_accounting() -> None:
    sup = PluginSupervisor()
    sup.note_attach("toy", "rx-1")
    sup.note_feed("toy", "rx-1", 0.001)
    sup.note_feed("toy", "rx-1", 0.2)  # slow (>50 ms)
    sup.note_crash("toy", "rx-1", RuntimeError("boom"))
    status = sup.status()
    entry = status["decoders"]["toy"]
    assert entry["attached_to"] == ["rx-1"]
    assert entry["attachments"][0]["feeds"] == 2
    assert entry["attachments"][0]["slow_feeds"] == 1
    assert entry["crashes"] == 1
    assert "boom" in entry["last_error"]
    sup.note_detach("toy", "rx-1")
    assert sup.status()["total_attached"] == 0
    # Crash history survives detach.
    assert sup.status()["decoders"]["toy"]["crashes"] == 1


def test_registry_discover_loads_entry_points() -> None:
    def _broken() -> None:
        raise ImportError("nope")

    eps = [
        SimpleNamespace(load=lambda: ToyDecoder),
        SimpleNamespace(load=_broken),
        SimpleNamespace(load=lambda: object),
    ]
    loaded = decoder_registry.discover(eps)
    assert loaded == ["toy"]
    assert decoder_registry.get("toy") is ToyDecoder
    # Idempotent: second discovery registers nothing new.
    assert decoder_registry.discover(eps) == []


def test_plugins_catalog_endpoint() -> None:
    client = TestClient(create_app(Settings(tier="dev")))
    r = client.get("/api/plugins")
    assert r.status_code == 200
    body = r.json()
    assert body["plugin_api_version"] == 1
    names = {d["name"] for d in body["decoders"]}
    assert len(names) == 18
    assert all(d["api_version"] == 1 for d in body["decoders"])
    assert any(s["source_type"] == "rtl_sdr" for s in body["sources"])
    assert body["supervisor"]["total_attached"] == 0


@pytest.mark.asyncio
async def test_crashing_decoder_counted_by_supervisor() -> None:
    decoder_registry.register(ToyCrashingDecoder)
    session = create_session(
        receiver_id="rx-sup-test",
        center_freq=14_150_000,
        sample_rate=250_000,
        mode="USB",
        source_type="simulated",
        source_kwargs={"sample_rate": 250_000, "realtime": False},
    )
    try:
        await session.attach_decoder("toy-crash")
        sup = get_supervisor()
        for _ in range(100):
            if sup.status()["decoders"].get("toy-crash", {}).get("crashes", 0) >= 1:
                break
            await asyncio.sleep(0.05)
        entry = sup.status()["decoders"]["toy-crash"]
        assert entry["crashes"] >= 1
        assert "synthetic decoder failure" in entry["last_error"]
    finally:
        await session.detach_decoder("toy-crash")
        await destroy_session("rx-sup-test")
