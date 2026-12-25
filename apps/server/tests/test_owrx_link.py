"""OWRX-Link v1 tests (slice-106).

Protocol unit tests (frame/block round-trips) plus an in-process
integration test: a real IqHub fed by SimulatedSource, served by
LinkServer, consumed by OwrXLinkSource — the same code paths the
two-container loopback simulation exercises.
"""

from __future__ import annotations

import asyncio
import socket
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


def test_rice_codec_roundtrip_with_outliers() -> None:
    """Codec 1 (Rice samples): exact at the quantization step, escape path exercised."""
    rng = np.random.default_rng(11)
    samples = (rng.standard_normal(4096) * 0.3).astype(np.float32)
    samples[100] = 0.99  # outlier forces large unary/escape territory
    iq = (samples[0::2] + 1j * samples[1::2]).astype(np.complex64)
    step = 1.0 / 4096.0
    frame = P.encode_iq_block(
        index=0, time_ns=1, epoch=0, slice_id=0, samples=iq,
        codec=P.CODEC_SAMPLES_RICE, step=step,
    )
    block = P.decode_iq_block(frame[P.HEADER_SIZE :])
    assert block.codec == P.CODEC_SAMPLES_RICE
    np.testing.assert_allclose(block.samples, iq, atol=step * 1.5)


def test_transform_codec_roundtrip() -> None:
    """Codec 2 (block DFT + Rice): quantization noise bounded by step."""
    t = np.arange(1024) / 1024.0
    iq = (0.5 * np.sin(2 * np.pi * 8 * t) + 0.1j * np.cos(2 * np.pi * 3 * t)).astype(np.complex64)
    step = 1.0 / 4096.0
    frame = P.encode_iq_block(
        index=0, time_ns=1, epoch=0, slice_id=0, samples=iq,
        codec=P.CODEC_TRANSFORM, step=step,
    )
    block = P.decode_iq_block(frame[P.HEADER_SIZE :])
    assert block.codec == P.CODEC_TRANSFORM
    err = float(np.sqrt(np.mean(np.abs(block.samples.astype(np.complex128) - iq) ** 2)))
    assert err < 4 * step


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


async def test_link_quality_floor_streams() -> None:
    """Slice-109: quality=floor:12 + coding=auto still streams decodable IQ."""
    hub, server, port = await _start_link_hub("rx-link-quality")
    gen = None
    try:
        src = OwrXLinkSource(
            host="127.0.0.1", port=port, sample_rate=240_000,
            quality="floor:12", coding="auto", chunk_size=4096,
        )
        gen = src.spawn(center_freq=7_100_000, sample_rate=240_000)
        chunk = await asyncio.wait_for(gen.__anext__(), timeout=10.0)
        assert chunk.size == 4096
        assert np.all(np.isfinite(chunk))
    finally:
        if gen is not None:
            await gen.aclose()
        await server.stop()
        await destroy_hub("rx-link-quality")


async def test_link_resume_from_cache() -> None:
    """Slice-109 (M4): reconnecting with resume=<index> replays from cache."""
    hub, server, port = await _start_link_hub("rx-link-resume")

    async def raw_connect() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            P.encode_frame(
                P.MSG_HELLO,
                P.encode_text({"name": "resume-test", "proto_min": 1, "proto_max": 1, "caps": 0}),
            )
        )
        await writer.drain()
        # Drain Info + State.
        seen = 0
        while seen < 2:
            msg_type, _f, _p = await asyncio.wait_for(P.read_frame(reader), timeout=10.0)
            if msg_type in (P.MSG_INFO, P.MSG_STATE):
                seen += 1
        writer.write(
            P.encode_frame(P.MSG_SET, P.encode_text({"streaming": 1, "name": "resume-test"}))
        )
        await writer.drain()
        return reader, writer

    try:
        reader, writer = await raw_connect()
        last_next = 0
        while last_next < 32768:
            msg_type, _f, payload = await asyncio.wait_for(P.read_frame(reader), timeout=10.0)
            if msg_type == P.MSG_IQ:
                block = P.decode_iq_block(payload)
                last_next = int(block.index + block.samples.size)
        writer.close()
        await writer.wait_closed()

        reader2, writer2 = await raw_connect()
        try:
            writer2.write(
                P.encode_frame(
                    P.MSG_SET,
                    P.encode_text({"subscribe": f"0:7100000:240000:{last_next}"}),
                )
            )
            await writer2.drain()
            first_index: int | None = None
            dropped: list[tuple[int, int]] = []
            while first_index is None:
                msg_type, _f, payload = await asyncio.wait_for(P.read_frame(reader2), timeout=10.0)
                if msg_type == P.MSG_DROPPED:
                    first, count, _epoch, _slice, _cause = struct.unpack(
                        P.DROPPED_FMT, payload[: P.DROPPED_SIZE]
                    )
                    dropped.append((first, count))
                elif msg_type == P.MSG_IQ:
                    first_index = int(P.decode_iq_block(payload).index)
            # Cache covered the gap: replay starts exactly at the resume
            # index (or a Dropped explains any shortfall).
            assert dropped or first_index == last_next, (dropped, first_index, last_next)
        finally:
            writer2.close()
            await writer2.wait_closed()
    finally:
        await server.stop()
        await destroy_hub("rx-link-resume")


async def test_spyserver_listener_streams_to_product_client() -> None:
    """Slice-110 (M5): our SpyServerSource streams from our listener."""
    from openwebrx_plus.link.spyserver_listener import SpyServerListener
    from openwebrx_plus.sources.spyserver import SpyServerSource

    hub, _link_server, _port = await _start_link_hub("rx-spy-listener")
    await _link_server.stop()
    listener = SpyServerListener(hub_getter=lambda: hub, port=0)
    port = await listener.start()
    gen = None
    try:
        src = SpyServerSource(host="127.0.0.1", port=port, sample_rate=240_000, chunk_size=4096)
        gen = src.spawn(center_freq=7_100_000, sample_rate=240_000)
        chunk = await asyncio.wait_for(gen.__anext__(), timeout=10.0)
        assert chunk.size == 4096
        assert src.device_info is not None
        assert src.device_info.maximum_sample_rate == 240_000
        assert listener.client_count == 1
    finally:
        if gen is not None:
            await gen.aclose()
        await listener.stop()
        await destroy_hub("rx-spy-listener")


async def test_spyserver_listener_device_info_wire() -> None:
    """Raw wire check: Hello -> DeviceInfo (msg 0) + ClientSync (msg 1)."""
    from openwebrx_plus.link.spyserver_listener import SpyServerListener

    hub, _link_server, _port = await _start_link_hub("rx-spy-wire")
    await _link_server.stop()
    listener = SpyServerListener(hub_getter=lambda: hub, port=0)
    port = await listener.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        body = struct.pack("<I", (2 << 24) | 1922) + b"wire-test"
        writer.write(struct.pack("<II", 0, len(body)) + body)
        await writer.drain()

        async def read_msg() -> tuple[int, int, bytes]:
            header = await asyncio.wait_for(reader.readexactly(20), timeout=5.0)
            proto, packed, stream, _seq, size = struct.unpack("<IIIII", header)
            assert proto == (2 << 24) | 1922
            payload = await reader.readexactly(size) if size else b""
            return packed & 0xFFFF, stream, payload

        msg_id, stream, dev_body = await read_msg()
        assert (msg_id, stream) == (0, 0)
        fields = struct.unpack("<12I", dev_body)
        assert fields[2] == 240_000  # max sample rate = hub rate
        msg_id2, stream2, sync_body = await read_msg()
        assert (msg_id2, stream2) == (1, 0)
        assert struct.unpack_from("<I", sync_body, 0)[0] == 1  # can_control
        writer.close()
        await writer.wait_closed()
    finally:
        await listener.stop()
        await destroy_hub("rx-spy-wire")


async def test_discovery_probe_roundtrip() -> None:
    """Slice-111 (M6): UDP responder answers a probe with matching nonce."""
    from openwebrx_plus.link.discovery import DiscoveryResponder, probe_peer

    responder = DiscoveryResponder(
        lambda: {"name": "test-peer", "link_port": 5556, "sample_rate": 240_000},
        host="127.0.0.1",
        port=0,
    )
    port = await responder.start()
    try:
        info = await probe_peer("127.0.0.1", port, timeout_s=2.0)
        assert info is not None
        assert info["name"] == "test-peer"
        assert info["sample_rate"] == 240_000
        assert info["nonce"]  # echoed probe nonce
        # Hostname targets resolve before send (live peer repro, slice-111).
        by_name = await probe_peer("localhost", port, timeout_s=2.0)
        assert by_name is not None and by_name["name"] == "test-peer"
    finally:
        await responder.stop()


async def test_discovery_probe_unreachable_returns_none() -> None:
    """Probing a silent port times out cleanly to None (never raises)."""
    from openwebrx_plus.link.discovery import probe_peer

    # Bind-then-release to get a likely-free UDP port.
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    free_port = sock.getsockname()[1]
    sock.close()
    assert await probe_peer("127.0.0.1", free_port, timeout_s=0.3) is None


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
