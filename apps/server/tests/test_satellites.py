"""Satellite pass prediction tests (slice-79) — SGP4 vs a classic ISS TLE."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from openwebrx_plus.api.rest import create_app
from openwebrx_plus.config import Settings
from openwebrx_plus.satellites import predict_passes

# Classic ISS example TLE (sgp4 documentation example, epoch 2008).
ISS_TLE1 = "1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927"
ISS_TLE2 = "2 25544  51.6416 247.4627 0006703  69.9862  25.2906 15.72125391563537"


def test_predict_passes_finds_iss_passes() -> None:
    # Start near the TLE epoch so the (old) elements are self-consistent.
    start = datetime(2008, 9, 20, tzinfo=UTC)
    passes = predict_passes(
        ISS_TLE1, ISS_TLE2, lat_deg=51.5, lon_deg=-0.12,
        hours=48.0, min_elevation_deg=10.0, downlink_hz=137_620_000.0, start=start,
        satellite_name="ISS (ZARYA)",
    )
    assert passes, "expected at least one ISS pass in 48 h over London"
    first = passes[0]
    assert first.satellite_name == "ISS (ZARYA)"
    aos = datetime.fromisoformat(first.aos_utc)
    tca = datetime.fromisoformat(first.tca_utc)
    los = datetime.fromisoformat(first.los_utc)
    assert aos <= tca <= los
    assert first.max_elevation_deg >= 10.0
    assert 0.0 <= first.aos_azimuth_deg < 360.0
    # Approaching pass: positive Doppler at AOS, receding (negative) at LOS.
    assert first.doppler_aos_hz is not None and first.doppler_aos_hz > 0
    assert first.doppler_los_hz is not None and first.doppler_los_hz < 0


def test_predict_passes_no_doppler_without_downlink() -> None:
    start = datetime(2008, 9, 20, tzinfo=UTC)
    passes = predict_passes(
        ISS_TLE1, ISS_TLE2, 0.0, 0.0, hours=2.0, start=start,
    )
    for p in passes:
        assert p.doppler_aos_hz is None and p.doppler_tca_hz is None


def test_satellites_endpoint_round_trip() -> None:
    client = TestClient(create_app(Settings(tier="dev")))
    r = client.post(
        "/api/satellites/passes",
        json={
            "tle1": ISS_TLE1,
            "tle2": ISS_TLE2,
            "lat": 51.5,
            "lon": -0.12,
            "hours": 48.0,
            "downlink_hz": 137_620_000.0,
            "name": "ISS (ZARYA)",
            "start_utc": "2008-09-20T00:00:00+00:00",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["passes"], body
    assert body["passes"][0]["max_elevation_deg"] >= 10.0

    r = client.post(
        "/api/satellites/passes",
        json={"tle1": "garbage", "tle2": "garbage", "lat": 0.0, "lon": 0.0},
    )
    assert r.status_code == 422
