"""Tests for audio-stage plugins (slice-89, plugin kind #2).

Covers: built-in stage registration, entry-point discovery with a
fake entry point (speaks the real loader contract), crash isolation
in SupervisedStageAdapter (passthrough, never silence), supervisor
accounting, session selection via DSPSettings.audio_stage (env),
and the unified /api/plugins catalog.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openwebrx_plus.plugins.audio_stages import (  # noqa: E402
    AudioStageManifest,
    AudioStagePlugin,
    SpectralSubtractionStage,
    SupervisedStageAdapter,
)
from openwebrx_plus.plugins.registry import audio_stage_registry  # noqa: E402
from openwebrx_plus.plugins.supervisor import get_supervisor  # noqa: E402


class _ExplodingStage(AudioStagePlugin):
    manifest = AudioStageManifest(
        name="exploding-test",
        version="0.0.1",
        label="Exploding test stage",
        description="Always raises — crash-isolation fixture.",
    )

    def process(self, pcm: np.ndarray) -> np.ndarray:
        raise RuntimeError("boom")


class _FakeEntryPoint:
    """Speaks the importlib.metadata loader contract used by discover()."""

    def __init__(self, obj: Any) -> None:
        self._obj = obj

    def load(self) -> Any:
        return self._obj

    def __str__(self) -> str:
        return "fake-ep"


def test_builtin_stage_registered() -> None:
    names = [m.name for m in audio_stage_registry.manifests()]
    assert "spectral-subtraction" in names
    stage = audio_stage_registry.create("spectral-subtraction")
    assert isinstance(stage, SpectralSubtractionStage)


def test_builtin_stage_processes_audio() -> None:
    stage = SpectralSubtractionStage()
    rng = np.random.default_rng(5)
    t = np.arange(4800) / 8000.0
    sig = (np.sin(2 * np.pi * 300 * t) * 4000 + rng.normal(0, 800, 4800)).astype(np.int16)
    out = stage.process(sig)
    assert out.dtype == np.int16
    assert out.size > 0
    assert float(np.sum(out.astype(np.float64) ** 2)) > 0


def test_discover_loads_fake_entry_point() -> None:
    loaded = audio_stage_registry.discover([_FakeEntryPoint(_ExplodingStage)])
    try:
        assert loaded == ["exploding-test"]
        assert audio_stage_registry.get("exploding-test") is _ExplodingStage
        # Second discovery is idempotent (name already registered).
        assert audio_stage_registry.discover([_FakeEntryPoint(_ExplodingStage)]) == []
    finally:
        audio_stage_registry.unregister("exploding-test")


def test_adapter_passthrough_on_crash_and_accounting() -> None:
    supervisor = get_supervisor()
    supervisor.reset()
    adapter = SupervisedStageAdapter(_ExplodingStage(), "rx-test-89")
    samples = np.arange(480, dtype=np.int16)
    out = adapter.feed(samples)
    # Crash isolation: original samples come back unchanged.
    assert np.array_equal(out, samples)
    status = supervisor.status()
    entry = status["audio_stages"]["exploding-test"]
    assert entry["attached_to"] == ["rx-test-89"]
    assert entry["calls"] == 1
    assert entry["errors"] == 1
    assert "boom" in entry["last_error"]
    adapter.close()
    assert supervisor.status()["audio_stages"]["exploding-test"]["attached_to"] == []


def test_plugins_endpoint_lists_audio_stages() -> None:
    from fastapi.testclient import TestClient

    from openwebrx_plus.api.rest import create_app
    from openwebrx_plus.config import Settings

    client = TestClient(create_app(Settings(tier="dev")))
    body = client.get("/api/plugins").json()
    names = [s["name"] for s in body["audio_stages"]]
    assert "spectral-subtraction" in names
    assert "audio_stages" in body["supervisor"]


async def test_session_selects_configured_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    from openwebrx_plus.sessions import create_session, destroy_session

    monkeypatch.setenv("OPENWEBRX_DSP__AUDIO_STAGE", "spectral-subtraction")
    session = create_session(
        receiver_id="rx-stage-live",
        center_freq=14_150_000,
        sample_rate=250_000,
        mode="USB",
        source_type="simulated",
        source_kwargs={"sample_rate": 250_000, "realtime": True},
    )
    try:
        applied, reason = await session.set_dsp_mode("ai")
        assert applied, reason
        assert isinstance(session._ai_denoiser, SupervisedStageAdapter)
        assert session._ai_denoiser.stage.manifest.name == "spectral-subtraction"
        applied, _ = await session.set_dsp_mode("raw")
        assert applied
        assert session._ai_denoiser is None
    finally:
        await destroy_session("rx-stage-live")


async def test_unknown_stage_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from openwebrx_plus.dsp.ai_denoise import AIDenoiser
    from openwebrx_plus.sessions import create_session, destroy_session

    monkeypatch.setenv("OPENWEBRX_DSP__AUDIO_STAGE", "no-such-stage-89")
    session = create_session(
        receiver_id="rx-stage-fallback",
        center_freq=14_150_000,
        sample_rate=250_000,
        mode="USB",
        source_type="simulated",
        source_kwargs={"sample_rate": 250_000, "realtime": True},
    )
    try:
        applied, reason = await session.set_dsp_mode("ai")
        assert applied, reason
        assert isinstance(session._ai_denoiser, AIDenoiser)
    finally:
        await destroy_session("rx-stage-fallback")
