"""OWRX-Link v1 tests (slice-106).

Protocol unit tests (frame/block round-trips) plus an in-process
integration test: a real IqHub fed by SimulatedSource, served by
LinkServer, consumed by OwrXLinkSource — the same code paths the
two-container loopback simulation exercises.
"""

from __future__ import annotations

import asyncio
import struct
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openwebrx_plus.link import protocol as P  # noqa: E402
from openwebrx_plus.link.server import LinkServer  # noqa: E402
from openwebrx_plus.sources import SimulatedSource  # noqa: E402
from openwebrx_plus.sources.owrx_link import OwrXLinkSource  # noqa: E402
from openwebrx_plus.sources.wideband import IqHub, destroy_hub, register_hub  # noqa: E402


def test_text_codec_roundtrip() -> None:
    payload = P.encode_text({"name": "peer", "proto_min": 1, "caps": 0})
    assert P.decode_text(payload) == {"name": "peer", "proto_min": "1", "caps": "0"}


def test_iq_block_roundtrip() -> None:
    rng = np.random.default_rng(3)
    samples = (rng.standard_normal(1024) + 1j * rng.standard_normal(1024)).astype(np.complex64)
    samples *= 0.25
    frame = P.encode_iq_block(
        index=8192,
        time_ns=123_456_789,
        epoch=2,
        slice_id=0,
        samples=samples,
        flags=P.FLAG_GAP_BEFORE,
        lost_before=17,
    )
    magic, msg_type, _flags, length = struct.unpack(P.HEADER_FMT, frame[: P.HEADER_SIZE])
    assert magic == P.MAGIC
    assert msg_type == P.MSG_IQ
    assert length == len(frame) - P.HEADER_SIZE
    block = P.decode_iq_block(frame[P.HEADER_SIZE :])
    assert block.index == 8192
    assert block.time_ns == 123_456_789
    assert block.epoch == 2
    assert block.flags == P.FLAG_GAP_BEFORE
    assert block.lost_before == 17
    assert block.samples.shape == samples.shape
    # int16 quantization at step 1/32768: error < 1 LSB.
    np.testing.assert_allclose(block.samples, samples, atol=2 / 32768)


def test_dropped_frame_layout() -> None:
    payload = P.encode_dropped(first_index=100, count=50, epoch=1, slice_id=0)
    fields = struct.unpack(P.DROPPED_FMT, payload[P.HEADER_SIZE :])
    assert fields == (100, 50, 1, 0, P.CAUSE_QUEUE_FULL)


async def _start_link_hub(receiver_id: str) -> tuple[IqHub, LinkServer, int]:
    source = SimulatedSource(
        signal_set="default",  # type: ignore[arg-type]
        sample_rate=240_000,
        chunk_size=8192,
        realtime=True,
    )
    hub = register_hub(
        IqHub(
            receiver_id=receiver_id,
            source=source,
            center_freq=7_100_000,
            sample_rate=240_000,
        )
    )
    await hub.start()
    server = LinkServer(hub_getter=lambda: hub, port=0)
    port = await server.start()
    return hub, server, port


async def test_link_streams_iq_end_to_end() -> None:
    hub, server, port = await _start_link_hub("rx-link-test")
    chunk: np.ndarray | None = None
    gen = None
    try:
        src = OwrXLinkSource(host="127.0.0.1", port=port, sample_rate=240_000, chunk_size=4096)
        gen = src.spawn(center_freq=7_100_000, sample_rate=240_000)
        chunk = await asyncio.wait_for(gen.__anext__(), timeout=10.0)
        assert chunk is not None
        assert chunk.dtype == np.complex64
        assert chunk.size == 4096
        assert server.client_count == 1
    finally:
        if gen is not None:
            await gen.aclose()
        await server.stop()
        await destroy_hub("rx-link-test")


async def test_link_auth_refused_without_token() -> None:
    hub, _server, _port = await _start_link_hub("rx-link-auth")
    server = _server
    # Restart the server with a token requirement on the same hub.
    await server.stop()
    server = LinkServer(hub_getter=lambda: hub, port=0, token="s3cret")
    port = await server.start()
    try:
        src = OwrXLinkSource(host="127.0.0.1", port=port, sample_rate=240_000)
        gen = src.spawn(center_freq=7_100_000, sample_rate=240_000)
        with pytest.raises(RuntimeError, match="unauthorized"):
            await asyncio.wait_for(gen.__anext__(), timeout=10.0)
    finally:
        await server.stop()
        await destroy_hub("rx-link-auth")


async def test_link_rate_mismatch_is_actionable() -> None:
    hub, server, port = await _start_link_hub("rx-link-rate")
    try:
        src = OwrXLinkSource(host="127.0.0.1", port=port, sample_rate=999_000)
        gen = src.spawn(center_freq=7_100_000, sample_rate=999_000)
        with pytest.raises(RuntimeError, match="240000"):
            await asyncio.wait_for(gen.__anext__(), timeout=10.0)
    finally:
        await server.stop()
        await destroy_hub("rx-link-rate")


async def test_shared_connection_two_slices_one_tcp() -> None:
    """Slice-108 (M3): two receivers to one peer share ONE connection."""
    hub, server, port = await _start_link_hub("rx-link-multi")
    gens = []
    try:
        wide = OwrXLinkSource(host="127.0.0.1", port=port, sample_rate=240_000, chunk_size=4096)
        narrow = OwrXLinkSource(host="127.0.0.1", port=port, sample_rate=120_000, chunk_size=4096)
        g1 = wide.spawn(center_freq=7_100_000, sample_rate=240_000)
        g2 = narrow.spawn(center_freq=7_050_000, sample_rate=120_000)
        gens = [g1, g2]
        c1 = await asyncio.wait_for(g1.__anext__(), timeout=10.0)
        c2 = await asyncio.wait_for(g2.__anext__(), timeout=10.0)
        assert c1.size == 4096 and c2.size == 4096
        # The whole point: one TCP connection, two slices.
        assert server.client_count == 1
        snap = server.clients_snapshot()
        assert snap[0]["slices"] == [0, 1]
    finally:
        for g in gens:
            await g.aclose()
        await server.stop()
        await destroy_hub("rx-link-multi")
    assert server.client_count == 0


async def test_link_floor_control_first_client_wins() -> None:
    """Raw-protocol probe: first Hello gets control=1, second gets 0."""
    hub, server, port = await _start_link_hub("rx-link-floor")
    writers: list[asyncio.StreamWriter] = []
    try:
        async def hello(name: str) -> dict[str, str]:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writers.append(writer)
            writer.write(
                P.encode_frame(
                    P.MSG_HELLO,
                    P.encode_text({"name": name, "proto_min": 1, "proto_max": 1, "caps": 0}),
                )
            )
            await writer.drain()
            state: dict[str, str] = {}
            while True:
                msg_type, _flags, payload = await asyncio.wait_for(
                    P.read_frame(reader), timeout=5.0
                )
                if msg_type == P.MSG_STATE:
                    state = P.decode_text(payload)
                    break
            return state

        first = await hello("first")
        second = await hello("second")
        assert first["control"] == "1"
        assert second["control"] == "0"
    finally:
        for w in writers:
            w.close()
        await server.stop()
        await destroy_hub("rx-link-floor")
