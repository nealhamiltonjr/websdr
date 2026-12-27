"""Wire-format dataclasses returned by the pycsdr DSP chains.

These mirror the binary wire format defined in
``packages/shared-types/src/fft.ts`` and ``packages/shared-types/src/audio.ts``.
The DSP chains return the raw payload (float32 bins for FFT, int16 PCM for
audio) plus enough metadata to pack the wire header — packing itself is the
caller's responsibility so that this module stays free of struct / asyncio
imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True, frozen=True)
class FftFrame:
    """One frame of FFT output — float32 dB power per bin, DC-centered.

    ``bins`` is a ``memoryview`` over a contiguous ``fft_size * 4`` byte
    float32 buffer. The DSP chain retains ownership of the underlying
    buffer; callers that need to hold the data past the next ``drain()``
    call should copy ``bytes(bins)``.
    """

    bins: memoryview
    fft_size: int
    center_freq: int
    sample_rate: int
    min_db: float
    max_db: float


@dataclass(slots=True, frozen=True)
class AudioFrame:
    """One frame of audio output — int16 mono PCM at ``sample_rate`` Hz."""

    pcm: memoryview
    sample_rate: int
    frame_count: int


# ----------------------------------------------------------------------------
# DSP control parameters (slice-5.2 — fine-grained controls)
# ----------------------------------------------------------------------------


@dataclass(slots=True)
class DSPParams:
    """Per-receiver DSP control parameters (slice-5.2).

    All fields are optional — ``None`` means "use the mode default". When
    any field changes, the ReceiverSession rebuilds the AudioChain so the
    new parameters take effect at the next IQ chunk.

    The struct is intentionally flat (no nesting) so the WS protocol can
    serialize it as a single JSON object without nested dicts.

    Fields:
        low_cut_hz / high_cut_hz
            Manual bandpass width override. When non-None, the chain's
            Bandpass block is built with these cuts instead of the mode
            profile defaults. Useful for narrowing SSB bandwidth on a
            noisy channel or widening AM for clearer audio.

        agc_enabled
            When True, an Agc block is inserted before the resampler.
            Slope/attack/decay are pycsdr defaults for now; per-mode AGC
            profiles land in slice-5.3.

        squelch_db
            When non-None, a Squelch block is inserted after the demod
            with the given threshold (in dBFS, 0 = max, -100 = silence).
            None = no squelch (always open).

        dc_block_enabled
            Toggles the DcBlock stage on AM/NFM demod output. Default True
            (matches the "classic" mode profile). Set to False for modes
            where DC is desirable (rare) or to compare carrier-leak
            behavior.

        deemphasis_enabled
            Toggles NfmDeemphasis / WfmDeemphasis on the demodulated
            audio. Default True for WFM; False for NFM (NfmDeemphasis
            is rarely needed for voice channels but useful for data
            modes).

        manual_gain_db
            When non-None, a Gain block with the given linear gain is
            inserted before the resampler. Use this when AGC is off and
            you want a fixed makeup gain.

        notch_enabled / notch_freq_hz / notch_q
            Slice-7 (LIVE): when ``notch_enabled`` is True and freq/Q
            are provided, a single-pole-pair complex IIR notch is
            applied to the IQ stream BEFORE the pycsdr chains. The
            notch rejects a narrow band at ``+notch_freq_hz`` offset
            from the SDR center (typical use: kill a 1 kHz spur from
            a switching PSU, or a CW carrier on top of a SSB signal
            you're trying to copy). Q controls bandwidth: 30 = ~33 Hz
            notch for typical CW interference, 100 = ~10 Hz for tight
            selective cut. Implementation: ``dsp.preprocess.NotchFilter``.

        noise_blanker_enabled / noise_blanker_threshold
            Slice-7 (LIVE): when enabled, an impulse-noise suppressor
            runs before the pycsdr chains. The blanker maintains a
            running noise-floor estimate and clips any sample whose
            magnitude exceeds ``threshold_db`` above the floor (default
            10 dB — gentle enough to leave voice intact, aggressive
            enough to kill lightning/ignition pulses). Implementation:
            ``dsp.preprocess.NoiseBlanker``.
    """

    low_cut_hz: float | None = None
    high_cut_hz: float | None = None
    agc_enabled: bool | None = None
    squelch_db: float | None = None
    dc_block_enabled: bool | None = None
    deemphasis_enabled: bool | None = None
    manual_gain_db: float | None = None
    # Slice-7 — notch + NB are now LIVE (dsp.preprocess.IQPreprocessor).
    notch_enabled: bool | None = None
    notch_freq_hz: float | None = None
    notch_q: float | None = None
    noise_blanker_enabled: bool | None = None
    noise_blanker_threshold: float | None = None
    # Slice-151: fields explicitly present in the source dict (set by
    # from_dict). merge() uses this to distinguish "clear back to
    # mode default" (explicit None) from "unchanged" (absent key).
    # Direct constructions leave it empty → legacy merge semantics.
    _explicit: frozenset[str] = field(default=frozenset(), repr=False, compare=False)

    def to_dict(self) -> dict[str, object]:
        """Serialize for WS metadata echoes + REST responses."""
        return {
            "low_cut_hz": self.low_cut_hz,
            "high_cut_hz": self.high_cut_hz,
            "agc_enabled": self.agc_enabled,
            "squelch_db": self.squelch_db,
            "dc_block_enabled": self.dc_block_enabled,
            "deemphasis_enabled": self.deemphasis_enabled,
            "manual_gain_db": self.manual_gain_db,
            "notch_enabled": self.notch_enabled,
            "notch_freq_hz": self.notch_freq_hz,
            "notch_q": self.notch_q,
            "noise_blanker_enabled": self.noise_blanker_enabled,
            "noise_blanker_threshold": self.noise_blanker_threshold,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> DSPParams:
        """Build a DSPParams from a dict (the WS /api params payload).

        Unknown fields are silently ignored so a client sending extra
        keys (e.g. a future ``agc_attack_ms`` field) doesn't crash older
        servers.
        """
        known = {
            k: v
            for k, v in data.items()
            if k
            in {
                "low_cut_hz",
                "high_cut_hz",
                "agc_enabled",
                "squelch_db",
                "dc_block_enabled",
                "deemphasis_enabled",
                "manual_gain_db",
                "notch_enabled",
                "notch_freq_hz",
                "notch_q",
                "noise_blanker_enabled",
                "noise_blanker_threshold",
            }
        }
        obj = cls(**known)  # type: ignore[arg-type]
        obj._explicit = frozenset(known.keys())
        return obj

    def merge(self, patch: DSPParams) -> DSPParams:
        """Merge ``patch`` onto ``self`` field-by-field (slice-151).

        Patches built via from_dict carry ``_explicit`` (the keys the
        client actually sent): those fields win — including explicit
        ``None``, which CLEARS the field back to the mode default.
        Previously None meant "unchanged", so there was no way to
        unset a cut/squelch once applied (the broken Wide button).
        Direct constructions (``_explicit`` empty) keep the legacy
        non-None-wins semantics.
        """
        fs = patch._explicit

        def pick(name: str):  # type: ignore[no-untyped-def]
            if fs:
                return getattr(patch, name) if name in fs else getattr(self, name)
            value = getattr(patch, name)
            return value if value is not None else getattr(self, name)

        return DSPParams(
            low_cut_hz=pick("low_cut_hz"),
            high_cut_hz=pick("high_cut_hz"),
            agc_enabled=pick("agc_enabled"),
            squelch_db=pick("squelch_db"),
            dc_block_enabled=pick("dc_block_enabled"),
            deemphasis_enabled=pick("deemphasis_enabled"),
            manual_gain_db=pick("manual_gain_db"),
            notch_enabled=pick("notch_enabled"),
            notch_freq_hz=pick("notch_freq_hz"),
            notch_q=pick("notch_q"),
            noise_blanker_enabled=pick("noise_blanker_enabled"),
            noise_blanker_threshold=pick("noise_blanker_threshold"),
        )

    @classmethod
    def defaults(cls) -> DSPParams:
        """A fresh DSPParams with all fields None — the "use mode defaults"
        state. Equivalent to ``DSPParams()`` but explicit for clarity."""
        return cls()


__all__ = ["AudioFrame", "DSPParams", "FftFrame"]
