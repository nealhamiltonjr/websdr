"""Tests for IQ recording (slice-61)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openwebrx_plus.recording import IqRecorder  # noqa: E402


def test_start_and_stop(tmp_path: Path) -> None:
    rec = IqRecorder(tmp_path)
    r = rec.start("rx-1", 14_200_000, 240_000)
    assert r.receiver_id == "rx-1"
    assert r.path.exists()
    assert rec.is_recording("rx-1")
    stopped = rec.stop("rx-1")
    assert stopped is not None
    assert stopped.stopped_at is not None
    assert not rec.is_recording("rx-1")


def test_write_data(tmp_path: Path) -> None:
    rec = IqRecorder(tmp_path)
    rec.start("rx-1", 14e6, 240_000)
    iq = np.array([1+1j, 2+2j, 3+3j], dtype=np.complex64)
    rec.write("rx-1", iq)
    stopped = rec.stop("rx-1")
    assert stopped is not None
    assert stopped.bytes_written == iq.nbytes
    # Verify the file contains the data.
    data = stopped.path.read_bytes()
    assert len(data) == iq.nbytes


def test_start_twice_raises(tmp_path: Path) -> None:
    rec = IqRecorder(tmp_path)
    rec.start("rx-1", 14e6, 240_000)
    with pytest.raises(ValueError, match="already recording"):
        rec.start("rx-1", 14e6, 240_000)


def test_stop_not_recording(tmp_path: Path) -> None:
    rec = IqRecorder(tmp_path)
    assert rec.stop("rx-1") is None


def test_list_recordings(tmp_path: Path) -> None:
    rec = IqRecorder(tmp_path)
    rec.start("rx-1", 14e6, 240_000)
    rec.write("rx-1", np.zeros(10, dtype=np.complex64))
    rec.stop("rx-1")
    recordings = rec.list_recordings()
    assert len(recordings) == 1
    assert recordings[0]["filename"].endswith(".cf32")
    assert recordings[0]["size_bytes"] > 0


async def test_session_writes_recorded_iq(tmp_path: Path) -> None:
    """Regression (slice-83): sessions must actually write IQ to the
    recorder — previously write() had no call sites and recordings
    were empty files."""
    from openwebrx_plus.recording import init_iq_recorder, reset_iq_recorder
    from openwebrx_plus.sessions import create_session, destroy_session

    recorder = init_iq_recorder(tmp_path)
    session = create_session(
        receiver_id="rx-rec-live",
        center_freq=14_150_000,
        sample_rate=250_000,
        mode="USB",
        source_type="simulated",
        source_kwargs={"sample_rate": 250_000, "realtime": True},
    )
    try:
        recorder.start("rx-rec-live", session.center_freq, session.sample_rate)
        await session.start()
        import asyncio

        await asyncio.sleep(0.5)
        stopped = recorder.stop("rx-rec-live")
        assert stopped is not None
        assert stopped.bytes_written > 0
        assert stopped.path.stat().st_size == stopped.bytes_written
    finally:
        await destroy_session("rx-rec-live")
        reset_iq_recorder()


def test_delete_recording(tmp_path: Path) -> None:
    rec = IqRecorder(tmp_path)
    rec.start("rx-1", 14e6, 240_000)
    rec.stop("rx-1")
    recordings = rec.list_recordings()
    filename = recordings[0]["filename"]
    assert rec.delete_recording(filename) is True
    assert len(rec.list_recordings()) == 0
    assert rec.delete_recording("nonexistent.cf32") is False


def test_creates_recordings_dir(tmp_path: Path) -> None:
    """The recordings dir is created if it doesn't exist."""
    d = tmp_path / "subdir" / "recordings"
    IqRecorder(d)
    assert d.exists()
