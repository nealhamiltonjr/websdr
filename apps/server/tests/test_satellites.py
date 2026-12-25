"""Satellite pass prediction tests (slice-79) — SGP4 vs a classic ISS TLE."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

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


async def test_scheduler_tick_lifecycle() -> None:
    """Start at AOS-pre_roll, Doppler-tune during pass, stop after LOS."""
    from datetime import timedelta

    from openwebrx_plus.satellites import SatelliteJob, SatelliteScheduler

    events: list[tuple[str, object]] = []

    async def on_start(job) -> None:  # noqa: ANN001 - fake callback
        events.append(("start", job.id))

    async def on_stop(job) -> None:  # noqa: ANN001
        events.append(("stop", job.id))

    async def on_tune(job, freq_hz: float) -> None:  # noqa: ANN001
        events.append(("tune", freq_hz))

    sched = SatelliteScheduler(on_start=on_start, on_stop=on_stop, on_tune=on_tune)
    job = SatelliteJob(
        id="job-1",
        name="ISS (ZARYA)",
        tle1=ISS_TLE1,
        tle2=ISS_TLE2,
        receiver_id="rx-sat",
        lat_deg=51.5,
        lon_deg=-0.12,
        downlink_hz=137_620_000.0,
        pre_roll_s=30.0,
        post_roll_s=30.0,
    )
    sched.add_job(job)
    start = datetime(2008, 9, 20, tzinfo=UTC)
    sched.refresh_next_pass(job, start)
    assert job.next_pass is not None
    aos = datetime.fromisoformat(job.next_pass.aos_utc)
    los = datetime.fromisoformat(job.next_pass.los_utc)
    tca = datetime.fromisoformat(job.next_pass.tca_utc)

    await sched.tick(aos - timedelta(seconds=60))
    assert events == [] and job.state == "scheduled"

    await sched.tick(aos - timedelta(seconds=10))
    assert job.state == "recording"
    assert ("start", "job-1") in events

    events.clear()
    await sched.tick(tca)
    tunes = [v for kind, v in events if kind == "tune"]
    assert tunes and abs(tunes[0] - 137_620_000.0) < 6000  # near-zero at TCA

    events.clear()
    await sched.tick(los + timedelta(seconds=31))
    assert ("stop", "job-1") in events
    assert job.state == "scheduled"


def test_satellite_jobs_crud() -> None:
    client = TestClient(create_app(Settings(tier="dev")))
    r = client.post(
        "/api/satellites/jobs",
        json={
            "tle1": ISS_TLE1,
            "tle2": ISS_TLE2,
            "receiver_id": "rx-default",
            "lat": 51.5,
            "lon": -0.12,
            "downlink_hz": 137_620_000.0,
            "name": "ISS (ZARYA)",
        },
    )
    assert r.status_code == 201, r.text
    job_id = r.json()["id"]
    r = client.get("/api/satellites/jobs")
    assert r.status_code == 200
    assert any(j["id"] == job_id for j in r.json()["jobs"])
    assert client.delete(f"/api/satellites/jobs/{job_id}").status_code == 204
    assert client.delete(f"/api/satellites/jobs/{job_id}").status_code == 404

    # Unknown receiver is a 404, garbage TLE a 422.
    r = client.post(
        "/api/satellites/jobs",
        json={"tle1": ISS_TLE1, "tle2": ISS_TLE2, "receiver_id": "rx-nope",
              "lat": 0.0, "lon": 0.0},
    )
    assert r.status_code == 404


def test_scheduler_persistence_roundtrip(tmp_path: Path) -> None:
    """Slice-96: jobs survive a scheduler restart via the JSON file."""
    from openwebrx_plus.satellites import SatelliteJob, SatelliteScheduler

    path = tmp_path / "satellite-jobs.json"
    sched = SatelliteScheduler(persist_path=path)
    job = SatelliteJob(
        id="persist-1",
        name="ISS (ZARYA)",
        tle1=ISS_TLE1,
        tle2=ISS_TLE2,
        receiver_id="rx-default",
        lat_deg=51.5,
        lon_deg=-0.12,
        downlink_hz=137_620_000.0,
        pre_roll_s=45.0,
    )
    sched.add_job(job)
    assert sched.save() is True
    assert path.exists()

    sched2 = SatelliteScheduler(persist_path=path)
    assert sched2.load() == 1
    loaded = sched2.get_job("persist-1")
    assert loaded is not None
    assert loaded.tle1 == ISS_TLE1 and loaded.tle2 == ISS_TLE2
    assert loaded.receiver_id == "rx-default"
    assert loaded.downlink_hz == 137_620_000.0
    assert loaded.pre_roll_s == 45.0


def test_scheduler_load_skips_corrupt_records(tmp_path: Path) -> None:
    from openwebrx_plus.satellites import SatelliteJob, SatelliteScheduler

    path = tmp_path / "satellite-jobs.json"
    good = SatelliteJob(
        id="good-1", name="ISS", tle1=ISS_TLE1, tle2=ISS_TLE2,
        receiver_id="rx-default", lat_deg=0.0, lon_deg=0.0,
    )
    bad = {"id": "bad-1", "tle1": "garbage", "tle2": "garbage", "receiver_id": "rx-default"}
    path.write_text(
        json.dumps({"version": 1, "jobs": [good.to_record(), bad, {"nope": 1}]}),
        encoding="utf-8",
    )
    sched = SatelliteScheduler(persist_path=path)
    assert sched.load() == 1
    assert sched.get_job("good-1") is not None
    # Wholly unreadable file: load returns 0 without raising.
    path.write_text("{ not json", encoding="utf-8")
    assert SatelliteScheduler(persist_path=path).load() == 0


def test_jobs_survive_app_restart(tmp_path: Path) -> None:
    """REST create on one app instance is visible on a fresh instance
    sharing the recordings dir (the slice-96 persistence contract)."""
    settings = Settings(tier="dev", recordings_dir=tmp_path)
    client1 = TestClient(create_app(settings))
    r = client1.post(
        "/api/satellites/jobs",
        json={
            "tle1": ISS_TLE1,
            "tle2": ISS_TLE2,
            "receiver_id": "rx-default",
            "lat": 51.5,
            "lon": -0.12,
            "name": "ISS (ZARYA)",
        },
    )
    assert r.status_code == 201, r.text
    job_id = r.json()["id"]
    assert (tmp_path / "satellite-jobs.json").exists()

    client2 = TestClient(create_app(settings))
    r = client2.get("/api/satellites/jobs")
    assert r.status_code == 200
    assert any(j["id"] == job_id for j in r.json()["jobs"])
