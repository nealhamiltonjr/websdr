"""Hubs/slices API + VFO tap admission quota (slice-75).

Covers GET /api/hubs (capture + taps listing) and the per-hub tap quota
enforced at spawn time (400 with a clear message, instead of a hub
subscriber-budget RuntimeError surfacing at stream time).
"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from openwebrx_plus.api.rest import create_app
from openwebrx_plus.config import Settings
from openwebrx_plus.sessions import create_session, destroy_session
from openwebrx_plus.sessions.registry import MAX_VFO_TAPS_PER_HUB, VfoValidationError


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(tier="dev")))


def test_hubs_lists_parent_and_taps(client: TestClient) -> None:
    # Keep the portal loop alive across requests (background stream tasks
    # get cancelled between calls without a context manager).
    client.__enter__()
    r = client.post(
        "/api/receivers",
        json={
            "receiver_id": "rx-hub-parent",
            "source_type": "simulated",
            "source_kwargs": {"signal_set": "ham_band", "realtime": True, "sample_rate": 240_000},
            "center_freq": 7_100_000,
            "sample_rate": 240_000,
            "mode": "USB",
        },
    )
    assert r.status_code == 201, r.text
    try:
        r = client.post(
            "/api/receivers",
            json={
                "receiver_id": "rx-hub-child",
                "source_type": "vfo",
                "source_kwargs": {"parent_receiver_id": "rx-hub-parent"},
                "center_freq": 7_074_000,
                "sample_rate": 12_000,
                "mode": "USB",
            },
        )
        assert r.status_code == 201, r.text

        # Hub subscriptions happen on the server's async stream tasks —
        # poll briefly until the tap's subscription lands.
        import time

        parent = None
        for _ in range(50):
            r = client.get("/api/hubs")
            assert r.status_code == 200
            hubs = {h["receiver_id"]: h for h in r.json()["hubs"]}
            if "rx-hub-parent" in hubs and hubs["rx-hub-parent"]["subscriber_count"] >= 1:
                parent = hubs["rx-hub-parent"]
                break
            time.sleep(0.1)
        assert parent is not None, "parent hub never gained subscribers"
        assert parent["center_freq"] == 7_100_000
        assert parent["sample_rate"] == 240_000
        assert parent["subscriber_count"] >= 1
        assert [t["receiver_id"] for t in parent["taps"]] == ["rx-hub-child"]
        assert parent["taps"][0]["center_freq"] == 7_074_000
    finally:
        try:
            client.delete("/api/receivers/rx-hub-child")
            client.delete("/api/receivers/rx-hub-parent")
        finally:
            client.__exit__(None, None, None)


async def test_vfo_tap_quota_enforced_at_create(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "openwebrx_plus.sessions.registry.MAX_VFO_TAPS_PER_HUB", 2
    )
    parent = create_session(
        receiver_id="rx-quota-parent",
        center_freq=7_100_000,
        sample_rate=240_000,
        mode="USB",
        source_type="simulated",
        source_kwargs={"sample_rate": 240_000, "realtime": True},
    )
    await parent.start()
    children = []
    try:
        for i in range(2):
            children.append(
                create_session(
                    receiver_id=f"rx-quota-child-{i}",
                    center_freq=7_074_000,
                    sample_rate=12_000,
                    mode="USB",
                    source_type="vfo",
                    source_kwargs={"parent_receiver_id": "rx-quota-parent"},
                )
            )
        with pytest.raises(VfoValidationError, match="VFO taps"):
            create_session(
                receiver_id="rx-quota-child-2",
                center_freq=7_074_000,
                sample_rate=12_000,
                mode="USB",
                source_type="vfo",
                source_kwargs={"parent_receiver_id": "rx-quota-parent"},
            )
        assert MAX_VFO_TAPS_PER_HUB == 6  # shipped default quota
    finally:
        for child in children:
            await destroy_session(child.receiver_id)
        await destroy_session(parent.receiver_id)


def test_audio_tap_records_wav(client: TestClient) -> None:
    """Slice-126: debug audio tap records sent PCM to a WAV with stats."""
    from pathlib import Path as _Path

    client.__enter__()
    r = client.post(
        "/api/receivers",
        json={
            "receiver_id": "rx-tap",
            "source_type": "simulated",
            "source_kwargs": {
                "signal_set": "ham_band",
                "realtime": True,
                "sample_rate": 240_000,
            },
            "center_freq": 7_100_000,
            "sample_rate": 240_000,
            "mode": "USB",
        },
    )
    assert r.status_code == 201, r.text
    wav_path = None
    try:
        start = client.post("/api/debug/audio-tap/rx-tap/start")
        assert start.status_code == 200, start.text
        time.sleep(1.5)
        stop = client.post("/api/debug/audio-tap/rx-tap/stop")
        assert stop.status_code == 200, stop.text
        stats = stop.json()
        assert stats["frames"] > 0
        assert stats["samples"] > 0
        wav_path = _Path(stats["path"])
        assert wav_path.exists() and wav_path.stat().st_size > 44
        # Idempotent stop: second call reports zero frames, no crash.
        again = client.post("/api/debug/audio-tap/rx-tap/stop")
        assert again.json()["frames"] == 0
    finally:
        if wav_path is not None:
            wav_path.unlink(missing_ok=True)
        client.delete("/api/receivers/rx-tap")


def test_out_of_span_tune_rejected_for_hub_parent(client: TestClient) -> None:
    """Slice-124: legacy-path tuning beyond the hub capture span is
    rejected (center unchanged) instead of demodulating garbage;
    in-span tuning still applies."""
    from openwebrx_plus.sessions.receiver_session import _default_fixture_path

    client.__enter__()
    fixture = _default_fixture_path(Settings())
    r = client.post(
        "/api/receivers",
        json={
            "receiver_id": "rx-clamp",
            "source_type": "file",
            "source_kwargs": {"file_path": str(fixture)},
            "center_freq": 14_150_000,
            "sample_rate": 250_000,
            "mode": "USB",
        },
    )
    assert r.status_code == 201, r.text

    def center_now() -> int:
        listing = client.get("/api/receivers").json()
        return int(next(
            rx["center_freq"] for rx in listing if rx["receiver_id"] == "rx-clamp"
        ))

    def send_tune(freq: int) -> None:
        with client.websocket_connect("/ws/rx-clamp") as ws:
            ws.send_text(json.dumps({
                "type": "control", "receiverId": "rx-clamp",
                "command": "setFrequency", "value": freq,
            }))
            time.sleep(0.6)

    try:
        send_tune(14_150_000 + 500_000)  # ±125 kHz span: far outside
        assert center_now() == 14_150_000
        send_tune(14_150_000 + 50_000)  # inside span: applies
        assert center_now() == 14_200_000
    finally:
        client.delete("/api/receivers/rx-clamp")
