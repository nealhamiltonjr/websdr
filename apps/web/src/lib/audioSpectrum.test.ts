// @vitest-environment node
import { describe, it, expect } from 'vitest';
import {
  AudioSpectrumHistory,
  fftInPlace,
  fftMagnitudesDb,
  TERRAIN_FFT_SIZE,
} from './audioSpectrum';

describe('fftInPlace', () => {
  it('impulse → flat spectrum', () => {
    const re = new Float32Array(8);
    re[0] = 1;
    const im = new Float32Array(8);
    fftInPlace(re, im);
    expect(Math.hypot(re[3], im[3])).toBeCloseTo(1, 5);
    expect(Math.hypot(re[0], im[0])).toBeCloseTo(1, 5);
  });

  it('bin-centred sine peaks at its bin', () => {
    const n = 256;
    const re = new Float32Array(n);
    const im = new Float32Array(n);
    for (let i = 0; i < n; i++) re[i] = Math.cos((2 * Math.PI * 16 * i) / n);
    fftInPlace(re, im);
    const mags = Array.from({ length: n / 2 }, (_, k) => Math.hypot(re[k], im[k]));
    expect(mags.indexOf(Math.max(...mags))).toBe(16);
  });
});

describe('fftMagnitudesDb', () => {
  it('full-scale sine reads ≈0 dBFS at its bin, neighbours far below', () => {
    const n = TERRAIN_FFT_SIZE;
    const s = new Float32Array(n);
    for (let i = 0; i < n; i++) s[i] = Math.cos((2 * Math.PI * 32 * i) / n);
    const mags = fftMagnitudesDb(s);
    expect(mags[32]).toBeGreaterThan(-1.5);
    expect(mags[32]).toBeLessThan(1.5);
    expect(mags[100]).toBeLessThan(-40);
  });
});

describe('AudioSpectrumHistory', () => {
  it('produces rows at hop cadence and truncates to maxFreq', () => {
    const h = new AudioSpectrumHistory(2000, 64);
    const s = new Int16Array(8192);
    for (let i = 0; i < s.length; i++) {
      s[i] = Math.round(16000 * Math.cos((2 * Math.PI * 1000 * i) / 8000));
    }
    expect(h.pushSamples(s, 8000)).toBe(true);
    const snap = h.snapshot();
    // 8192 samples → (8192-256)/128+1 = 63 rows; cols to 2000 Hz @31.25 Hz/bin = 65
    expect(snap.rows).toBe(63);
    expect(snap.cols).toBe(65);
    // 1000 Hz sine → bin 32 is the row peak.
    const row = snap.data.subarray(0, snap.cols);
    expect(row.indexOf(Math.max(...row))).toBe(32);
  });

  it('caps rows at maxRows (ring)', () => {
    const h = new AudioSpectrumHistory(2000, 4);
    const s = new Int16Array(8192).fill(1000);
    h.pushSamples(s, 8000);
    expect(h.snapshot().rows).toBe(4);
  });
});
