"""FFT configurability + level-calibration profiles (slice-73).

Covers: calibration service defaults/persistence, calibration REST
round-trip (with the singleton reset the XDG-tmp pattern needs), and
FFT size/fps at creation + live resize via set_fft_params.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openwebrx_plus.api.rest import create_app
from openwebrx_plus.config import Settings
from openwebrx_plus.config.calibration import (
    CalibrationService,
    reset_calibration_service,
)
from openwebrx_plus.config.user_settings import reset_user_settings_service
from openwebrx_plus.sessions import create_session, destroy_session


@pytest.fixture(autouse=True)
def _reset_singletons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    reset_user_settings_service()
    reset_calibration_service()
    yield
    reset_user_settings_service()
    reset_calibration_service()


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(tier="dev")))


def test_calibration_defaults_are_uncalibrated_dbfs(tmp_path: Path) -> None:
    svc = CalibrationService(path=tmp_path / "calibration.toml")
    profile = svc.profile_for("rtl_sdr")
    assert profile.measured is False
    assert profile.offset_db == 0.0
    assert profile.to_dict()["reference"] == "dBFS"
    # Unknown/plugin source types get an uncalibrated default, not an error.
    assert svc.profile_for("some_future_plugin").to_dict()["reference"] == "dBFS"


def test_calibration_persists_across_service_instances(tmp_path: Path) -> None:
    path = tmp_path / "calibration.toml"
    svc = CalibrationService(path=path)
    asyncio.run(svc.update("rtl_sdr", -42.5, True, "measured vs HP 8648"))
    reloaded = CalibrationService(path=path)
    profile = reloaded.profile_for("rtl_sdr")
    assert profile.offset_db == -42.5
    assert profile.measured is True
    assert profile.to_dict()["reference"] == "dBm"


def test_calibration_rest_round_trip(client: TestClient) -> None:
    r = client.get("/api/calibration")
    assert r.status_code == 200
    names = {p["source_type"] for p in r.json()["profiles"]}
    assert "rtl_sdr" in names and "simulated" in names

    r = client.put(
        "/api/calibration/rtl_sdr",
        json={"offset_db": -30.0, "measured": True, "note": "bench"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["offset_db"] == -30.0
    assert body["measured"] is True
    assert body["reference"] == "dBm"

    r = client.put(
        "/api/calibration/rtl_sdr", json={"offset_db": 9999.0, "measured": True}
    )
    assert r.status_code == 422


def test_create_receiver_fft_params(client: TestClient) -> None:
    r = client.post(
        "/api/receivers",
        json={
            "receiver_id": "rx-fft-test",
            "source_type": "simulated",
            "fft_size": 4096,
            "fft_fps": 25,
        },
    )
    assert r.status_code == 201
    assert r.json()["fft_size"] == 4096
    assert r.json()["fft_fps"] == 25
    try:
        listing = client.get("/api/receivers").json()
        mine = [x for x in listing if x["receiver_id"] == "rx-fft-test"][0]
        assert mine["fft_size"] == 4096
        assert mine["calibration"]["reference"] == "dBFS"  # simulated unmeasured
    finally:
        client.delete("/api/receivers/rx-fft-test")


def test_create_receiver_rejects_non_pow2_fft(client: TestClient) -> None:
    r = client.post(
        "/api/receivers",
        json={"source_type": "simulated", "fft_size": 1000},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_set_fft_params_live_resize() -> None:
    session = create_session(
        receiver_id="rx-fft-resize",
        center_freq=14_150_000,
        sample_rate=250_000,
        mode="USB",
        source_type="simulated",
        source_kwargs={"sample_rate": 250_000, "realtime": False},
        fft_size=1024,
        fft_fps=10,
    )
    try:
        await session.start()
        assert session._fft_chain is not None
        assert session._fft_chain.fft_size == 1024

        ok, _ = await session.set_fft_params(fft_size=2048, fft_fps=30)
        assert ok is True
        assert session.fft_size == 2048
        assert session.fft_fps == 30
        assert session._fft_chain is not None
        assert session._fft_chain.fft_size == 2048

        ok, reason = await session.set_fft_params(fft_size=1000)
        assert ok is False and "power of two" in reason
        assert session.fft_size == 2048  # unchanged on rejection

        ok, reason = await session.set_fft_params(fft_fps=0)
        assert ok is False
        assert session.fft_fps == 30
    finally:
        await destroy_session("rx-fft-resize")
