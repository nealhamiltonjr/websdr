// @vitest-environment node
import { describe, it, expect } from 'vitest';
import {
  DSP_MODE_OPTIONS,
  DEFAULT_GAIN_RANGE,
  formatGainDb,
  tuneSliderBounds,
} from './tuningControls';

describe('formatGainDb', () => {
  it('formats manual gains with an explicit sign and one decimal', () => {
    expect(formatGainDb(6)).toBe('+6.0 dB');
    expect(formatGainDb(-3.5)).toBe('-3.5 dB');
    expect(formatGainDb(0)).toBe('+0.0 dB');
    expect(formatGainDb(32.5)).toBe('+32.5 dB');
  });

  it('formats auto (null) as "auto"', () => {
    expect(formatGainDb(null)).toBe('auto');
  });
});

describe('DSP_MODE_OPTIONS (ADR-002 surface)', () => {
  it('lists all four modes in the ADR order', () => {
    expect(DSP_MODE_OPTIONS.map((o) => o.value)).toEqual(['raw', 'classic', 'ai', 'cascade']);
  });

  it('all four modes are available end-to-end (slice-10 flipped the gate)', () => {
    const byValue = Object.fromEntries(DSP_MODE_OPTIONS.map((o) => [o.value, o]));
    expect(byValue.raw.available).toBe(true);
    expect(byValue.classic.available).toBe(true);
    expect(byValue.ai.available).toBe(true);
    expect(byValue.cascade.available).toBe(true);
    // The ai/cascade hints must explain what they do (Stage 2a denoiser).
    expect(byValue.ai.hint).toMatch(/AI denoiser/);
    expect(byValue.cascade.hint).toMatch(/cascade/);
  });
});

describe('DEFAULT_GAIN_RANGE', () => {
  it('covers the RTL-SDR-class 0–49 dB span', () => {
    expect(DEFAULT_GAIN_RANGE).toEqual([0, 49]);
  });
});

describe('tuneSliderBounds (slice-125)', () => {
  it('Kiwi slider spans the hardware range 0–30 MHz', () => {
    expect(tuneSliderBounds(14_205_000, 12_000, 'kiwi')).toEqual({
      min: 0,
      max: 30_000_000,
      step: 1000,
    });
  });

  it('wideband sources span ±1 capture width around center', () => {
    expect(tuneSliderBounds(14_150_000, 250_000, 'file')).toEqual({
      min: 13_900_000,
      max: 14_400_000,
      step: 1250,
    });
  });

  it('clamps min at 0 and survives zero sample rate', () => {
    const b = tuneSliderBounds(100_000, 0, 'rtl_sdr');
    expect(b.min).toBe(0);
    expect(b.max).toBe(100_000 + 250_000);
  });
});
