"""Audio-stage plugins — DSP blocks on the demodulated audio path (slice-89).

Second plugin kind after decoders (slice-76, ADR-003): an audio stage
transforms 8 kHz mono int16 PCM into int16 PCM (denoise, EQ, gating…)
inside the session's AI-mode slot. The session picks the stage by
name from ``DSPSettings.audio_stage``; empty means the built-in
selection (DeepFilterNet3 when promoted, else the numpy denoiser —
both unchanged).

Contract: ``process()`` is synchronous numpy work called from the
session audio loop. Implementations must return int16 of plausible
length (streaming stages may lag by a frame or two — see the numpy
AIDenoiser for the shape of that contract). Crash isolation lives in
:class:`SupervisedStageAdapter`: a raising stage degrades to
passthrough audio and is accounted in the supervisor, never to a
broken stream.

External stages register via the ``openwebrx_plus.audio_stages``
entry-point group (see docs/PLUGIN_SDK.md).
"""

from __future__ import annotations

from abc import ABC
from typing import Any, ClassVar

import numpy as np

from .base import PLUGIN_API_VERSION


class AudioStageManifest:
    """Static description of an audio-stage plugin."""

    def __init__(
        self,
        *,
        name: str,
        version: str,
        label: str,
        description: str,
        api_version: int = PLUGIN_API_VERSION,
    ) -> None:
        self.name = name
        self.version = version
        self.label = label
        self.description = description
        self.api_version = api_version

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "label": self.label,
            "description": self.description,
            "api_version": self.api_version,
        }


class AudioStagePlugin(ABC):
    """In-process audio-stage plugin contract (slice-89).

    Subclasses set ``manifest`` and implement ``process``. ``drain``
    flushes streaming tails (default: nothing). ``reset`` drops
    inter-frame state (mode switches).
    """

    manifest: ClassVar[AudioStageManifest]

    def process(self, pcm: np.ndarray) -> np.ndarray:
        """Transform one int16 mono chunk; return int16 PCM."""
        return pcm

    def drain(self) -> np.ndarray:
        """Flush buffered tail samples (empty by default)."""
        return np.zeros(0, dtype=np.int16)

    def reset(self) -> None:  # noqa: B027 — optional hook, not abstract
        """Drop inter-frame state."""

    def status(self) -> dict[str, Any]:
        """Live counters for status surfaces (default: none)."""
        return {}


class SpectralSubtractionStage(AudioStagePlugin):
    """Built-in stage: the numpy spectral-subtraction denoiser.

    Registered by default so the audio-stage registry is non-empty
    out of the box and operators can pin AI mode to this exact
    behaviour by name (``audio_stage = "spectral-subtraction"``)
    regardless of the DeepFilterNet promotion gate.
    """

    manifest: ClassVar[AudioStageManifest] = AudioStageManifest(
        name="spectral-subtraction",
        version="1.0.0",
        label="Spectral subtraction (numpy)",
        description="Classical adaptive spectral-subtraction denoiser (Stage 2a).",
    )

    def __init__(self, sample_rate: int = 8000) -> None:
        from ..dsp.ai_denoise import AIDenoiser, AIDenoiserConfig

        self._denoiser = AIDenoiser(config=AIDenoiserConfig(sample_rate=sample_rate))

    def process(self, pcm: np.ndarray) -> np.ndarray:
        return self._denoiser.feed(pcm)

    def drain(self) -> np.ndarray:
        return self._denoiser.drain()

    def reset(self) -> None:
        self._denoiser.reset()


class SupervisedStageAdapter:
    """feed/drain/reset-compatible wrapper with crash isolation + accounting.

    Wraps one stage instance for one receiver session. Exceptions in
    the stage are caught, counted in the supervisor, and degraded to
    passthrough of the original samples — audio must never die
    because a plugin did.
    """

    def __init__(self, stage: AudioStagePlugin, receiver_id: str) -> None:
        self.stage = stage
        self.receiver_id = receiver_id
        from .supervisor import get_supervisor

        self._supervisor = get_supervisor()
        self._supervisor.note_stage_attach(stage.manifest.name, receiver_id)

    def feed(self, samples: np.ndarray) -> np.ndarray:
        import time

        name = self.stage.manifest.name
        t0 = time.monotonic()
        try:
            out = self.stage.process(samples)
        except Exception as exc:  # noqa: BLE001 — isolation is the point
            self._supervisor.note_stage_call(name, self.receiver_id, time.monotonic() - t0, exc)
            return samples
        self._supervisor.note_stage_call(name, self.receiver_id, time.monotonic() - t0, None)
        return out

    def drain(self) -> np.ndarray:
        try:
            return self.stage.drain()
        except Exception:  # noqa: BLE001 — flush must not break the stream
            return np.zeros(0, dtype=np.int16)

    def reset(self) -> None:
        self.stage.reset()

    def close(self) -> None:
        self._supervisor.note_stage_detach(self.stage.manifest.name, self.receiver_id)
