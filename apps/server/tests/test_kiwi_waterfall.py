"""Kiwi W/F frame decoding."""

from __future__ import annotations

import struct

import numpy as np

from openwebrx_plus.sources.kiwi import parse_wf_frame


def _frame(start_khz: float, zoom: int, level: int = 160) -> bytes:
    x_bin = round(start_khz / 30_000 * (1024 << 14))
    return b"W/F\x00" + struct.pack("<III", x_bin, zoom, 7) + bytes([level]) * 1024


def test_axis_comes_from_the_frame() -> None:
    row = parse_wf_frame(_frame(7015.0, 10))
    assert row is not None
    bins, center, span = row
    assert span == 29_297
    assert abs(center - (7_015_000 + span // 2)) <= 2
    assert np.allclose(bins, 160 - 255 - 13)


def test_rejects_other_messages() -> None:
    assert parse_wf_frame(b"MSG wf_setup") is None
    assert parse_wf_frame(_frame(7000.0, 10)[:-1]) is None
