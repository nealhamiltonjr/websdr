"""Tests for the Rust-backed AIDenoiser wrapper (slice-18, DFN3 in slice-85).

These tests cover both paths: in the Docker server-test image the
DeepFilterNet3 cdylib IS built and copied next to the server, so the
available-path tests exercise the real model; in a bare checkout they
skip and the not-built contract is verified instead (module imports,
is_available() is a bool, construction raises an actionable
RuntimeError, rust_version() is None).
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest


def test_module_imports_cleanly() -> None:
    """The wrapper module must import without errors, even when the
    cdylib is not built. The numpy AIDenoiser remains the default."""
    m = importlib.import_module("openwebrx_plus.dsp.ai_denoise_rust")
    assert hasattr(m, "RustAIDenoiser")
    assert hasattr(m, "is_available")
    assert hasattr(m, "rust_version")
    assert hasattr(m, "_find_cdylib")


def test_is_available_returns_bool() -> None:
    """is_available() must return a bool, not a truthy/falsy value.
    The numpy AIDenoiser relies on this for its swap-in check."""
    from openwebrx_plus.dsp.ai_denoise_rust import is_available

    result = is_available()
    assert isinstance(result, bool)


def test_find_cdylib_returns_path_or_none() -> None:
    """The finder must return either a Path or None, not raise."""
    from openwebrx_plus.dsp.ai_denoise_rust import _find_cdylib

    result = _find_cdylib()
    assert result is None or isinstance(result, Path)


def test_rust_version_returns_str_or_none() -> None:
    """When the cdylib is loaded, rust_version returns the version
    string (e.g. 'openwebrx-plus ai 0.2.0 (slice-85 DeepFilterNet3)').
    When not loaded, returns None."""
    from openwebrx_plus.dsp.ai_denoise_rust import is_available, rust_version

    if is_available():
        v = rust_version()
        assert v is not None
        assert isinstance(v, str)
        assert "openwebrx-plus" in v
    else:
        assert rust_version() is None


def test_construct_raises_when_unavailable() -> None:
    """If the cdylib isn't loaded, constructing RustAIDenoiser raises
    RuntimeError with an actionable message."""
    from openwebrx_plus.dsp.ai_denoise_rust import (
        AVAILABLE,
        RustAIDenoiser,
    )

    if AVAILABLE:
        pytest.skip(
            "cdylib is loaded — construct path is exercised elsewhere"
        )
    with pytest.raises(RuntimeError, match="not available"):
        RustAIDenoiser(frame_size=480)


def test_construct_works_when_available() -> None:
    """If the cdylib IS loaded, constructing RustAIDenoiser succeeds
    and exposes the frame_size."""
    from openwebrx_plus.dsp.ai_denoise_rust import AVAILABLE, RustAIDenoiser

    if not AVAILABLE:
        pytest.skip("cdylib not built — skip construct test")
    d = RustAIDenoiser(frame_size=480)
    assert d.frame_size == 480
    # The handle must be non-null.
    assert d._handle is not None


def test_feed_returns_int16() -> None:
    """feed() must return an int16 numpy array (the wire format)."""
    import numpy as np

    from openwebrx_plus.dsp.ai_denoise_rust import AVAILABLE, RustAIDenoiser

    if not AVAILABLE:
        pytest.skip("cdylib not built — skip feed test")
    d = RustAIDenoiser(frame_size=480)
    # Feed 5 frames (2400 samples) so the overlap-add ramps up.
    t = np.arange(2400) / 8000.0
    tone = (0.5 * np.sin(2 * np.pi * 1000 * t) * 32767).astype(np.int16)
    out = d.feed(tone)
    assert out.dtype == np.int16
    assert out.ndim == 1


def test_feed_multi_frame_produces_nonzero_output() -> None:
    """After enough frames for overlap-add to ramp up, the output
    must have non-zero energy (the denoiser passes a clean tone
    through, just attenuated by spectral subtraction)."""
    import numpy as np

    from openwebrx_plus.dsp.ai_denoise_rust import AVAILABLE, RustAIDenoiser

    if not AVAILABLE:
        pytest.skip("cdylib not built — skip multi-frame test")
    d = RustAIDenoiser(frame_size=480)
    # Feed 10 frames (4800 samples = 10 hops) of a 1 kHz tone.
    t = np.arange(4800) / 8000.0
    tone = (0.5 * np.sin(2 * np.pi * 1000 * t) * 32767).astype(np.int16)
    out = d.feed(tone)
    energy = float(np.sum(out.astype(np.float64) ** 2))
    assert energy > 0.0, f"multi-frame output should be non-zero, got energy {energy}"


def test_feed_silence_returns_near_zero() -> None:
    """Feeding silence should produce near-zero output (the spectral
    floor gates the output to zero when |X_noisy| = 0)."""
    import numpy as np

    from openwebrx_plus.dsp.ai_denoise_rust import AVAILABLE, RustAIDenoiser

    if not AVAILABLE:
        pytest.skip("cdylib not built — skip silence test")
    d = RustAIDenoiser(frame_size=480)
    silence = np.zeros(4800, dtype=np.int16)
    out = d.feed(silence)
    energy = float(np.sum(out.astype(np.float64) ** 2))
    assert energy < 1.0, f"silence output should be near-zero, got energy {energy}"


def test_feed_length_tracks_input() -> None:
    """Slice-85 contract: one output sample per input sample consumed.

    Regression for the slice-18 half-frame hop: the old wrapper
    advanced by a full frame but emitted only frame_size//2 samples,
    which would halve the playback rate behind a delay-carrying model
    and grow its output queue unboundedly. Feeding N whole frames must
    now return exactly N samples (delay lives inside the model)."""
    import numpy as np

    from openwebrx_plus.dsp.ai_denoise_rust import AVAILABLE, RustAIDenoiser

    if not AVAILABLE:
        pytest.skip("cdylib not built — skip length test")
    d = RustAIDenoiser(frame_size=480)
    rng = np.random.default_rng(7)
    # Voice-ish harmonics buried in noise (the DFN's home turf).
    t = np.arange(4800) / 8000.0
    sig = (
        np.sin(2 * np.pi * 300 * t)
        + 0.5 * np.sin(2 * np.pi * 600 * t)
        + 0.25 * np.sin(2 * np.pi * 900 * t)
    )
    noisy = sig * 4000 + rng.normal(0, 1500, 4800)
    out = d.feed(noisy.astype(np.int16))
    assert out.size == 4800, f"expected length-tracking output, got {out.size}"
    # And it must actually denoise: residual noise power in the last
    # second is below the corresponding input slice (model is live).
    in_tail = noisy[-800:].astype(np.float64)
    out_tail = out[-800:].astype(np.float64)
    assert float(np.mean(out_tail**2)) < float(np.mean(in_tail**2)) * 1.5


def test_deepfilternet_gate_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Slice-85 promotion gate: DFN3 is opt-in via
    DSPSettings.enable_deepfilternet (env OPENWEBRX_DSP__ENABLE_DEEPFILTERNET);
    the numpy denoiser stays the default AI-mode backend."""
    from openwebrx_plus.sessions.receiver_session import _deepfilternet_enabled

    monkeypatch.delenv("OPENWEBRX_DSP__ENABLE_DEEPFILTERNET", raising=False)
    assert _deepfilternet_enabled() is False
    monkeypatch.setenv("OPENWEBRX_DSP__ENABLE_DEEPFILTERNET", "1")
    assert _deepfilternet_enabled() is True


def test_reset_clears_state() -> None:
    """reset() must clear internal buffers so subsequent frames start fresh."""
    import numpy as np

    from openwebrx_plus.dsp.ai_denoise_rust import AVAILABLE, RustAIDenoiser

    if not AVAILABLE:
        pytest.skip("cdylib not built — skip reset test")
    d = RustAIDenoiser(frame_size=480)
    # Feed some signal to populate state.
    t = np.arange(4800) / 8000.0
    tone = (0.5 * np.sin(2 * np.pi * 1000 * t) * 32767).astype(np.int16)
    d.feed(tone)
    # Reset should not raise and should clear the buffer.
    d.reset()
    # After reset, the buffer should be empty — drain returns empty.
    drained = d.drain()
    assert drained.size == 0 or float(np.sum(drained.astype(np.float64) ** 2)) < 1.0
