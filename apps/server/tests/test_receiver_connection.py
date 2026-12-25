"""Connection status + receiver URL probe tests (slice-99).

Status lifecycle uses a live simulated session (real frames, real
task lifecycle). The probe's HTTP layer is a fake transport speaking
real HTTP — the classifier itself is pure.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openwebrx_plus.sources.probe import (  # noqa: E402
    classify_receiver_html,
    probe_receiver_url,
)


def test_classify_receiver_html() -> None:
    assert classify_receiver_html('<script src="kiwisdr.min.js"></script>') == "kiwi"
    assert classify_receiver_html("<title>KiwiSDR</title>") == "kiwi"
    assert classify_receiver_html("<title>OpenWebRX+</title>") == "openwebrx"
    assert classify_receiver_html("<html>hello</html>") == "unknown"


async def test_probe_detects_kiwi_via_transport() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/"
        return httpx.Response(
            200,
            text="<html><head><title>My Kiwi</title></head>"
            "<script src=\"kiwisdr.min.js\"></script></html>",
        )

    result = await probe_receiver_url(
        "http://kiwi.example:8073", transport=httpx.MockTransport(handler)
    )
    assert result["kind"] == "kiwi"
    assert result["title"] == "My Kiwi"


async def test_probe_unreachable_is_unknown_not_exception() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    result = await probe_receiver_url(
        "http://127.0.0.1:9", transport=httpx.MockTransport(handler)
    )
    assert result["kind"] == "unknown"
    assert "error" in result

    bad = await probe_receiver_url("ftp://nope")
    assert bad["kind"] == "unknown"
    assert "unparseable" in bad["error"]


async def test_connection_status_lifecycle() -> None:
    from openwebrx_plus.sessions import create_session, destroy_session

    session = create_session(
        receiver_id="rx-conn-status",
        center_freq=14_150_000,
        sample_rate=250_000,
        mode="USB",
        source_type="simulated",
        source_kwargs={"sample_rate": 250_000, "realtime": True},
    )
    try:
        status = session.connection_status()
        assert status["state"] == "idle"
        assert status["error"] is None
        assert status["last_frame_age_s"] is None

        await session.start()
        await asyncio.sleep(0.6)
        status = session.connection_status()
        assert status["state"] == "streaming", status
        assert status["last_frame_age_s"] is not None
        assert status["fft_frames"] > 0

        # Backdate the last frame: task alive but silent -> stale.
        session._last_frame_at = time.monotonic() - 30.0
        assert session.connection_status()["state"] == "stale"

        # Terminal error + task gone -> error with the message retained.
        session._stream_error = "TimeoutError: handshake timed out"
        await session.stop()
        status = session.connection_status()
        assert status["state"] == "error"
        assert "TimeoutError" in status["error"]
    finally:
        await destroy_session("rx-conn-status")


def test_connections_endpoint_shape() -> None:
    """Slice-107: /api/connections aggregates receiver + link health."""
    from fastapi.testclient import TestClient

    from openwebrx_plus.api.rest import create_app
    from openwebrx_plus.config import Settings

    client = TestClient(create_app(Settings(tier="dev")))
    body = client.get("/api/connections").json()
    assert body["link"]["enabled"] is False
    assert body["link"]["clients"] == []
    mine = [r for r in body["receivers"] if r["receiver_id"] == "rx-default"]
    assert mine, body
    assert mine[0]["connection"]["state"] in ("idle", "streaming", "stale", "error")
    assert mine[0]["source_label"]


def test_receivers_endpoint_includes_connection() -> None:
    from fastapi.testclient import TestClient

    from openwebrx_plus.api.rest import create_app
    from openwebrx_plus.config import Settings

    client = TestClient(create_app(Settings(tier="dev")))
    body = client.get("/api/receivers").json()
    mine = [r for r in body if r["receiver_id"] == "rx-default"]
    assert mine, body
    conn = mine[0]["connection"]
    assert conn is not None
    assert conn["state"] in ("idle", "streaming", "stale", "error")
    assert "endpoint" in mine[0]["source"]
