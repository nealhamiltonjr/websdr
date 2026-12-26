// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { AutoRanger } from './autoRange';

/** 1024 bins: 1000 at `floor`, 24 at `peak`. */
function frame(floor: number, peak: number): Float32Array {
  const a = new Float32Array(1024).fill(floor);
  a.fill(peak, 1000);
  return a;
}

describe('AutoRanger (slice-131/132, median-anchored 145/147)', () => {
  it('first update snaps to median@8% with spread-derived width', () => {
    // frame(-80,-40): median=-80, p5=-80, p99=-40 → width=(-32)-(-86)=54
    // tMin = -80 - 0.08*54 = -84.32, tMax = -30.32
    const r = new AutoRanger(-100, -20);
    const out = r.update(frame(-80, -40));
    expect(out.minDb).toBeCloseTo(-84.32, 5);
    expect(out.maxDb).toBeCloseTo(-30.32, 5);
  });

  it('gives narrow distributions the 35 dB minimum width (median-anchored)', () => {
    const r = new AutoRanger(-100, -20);
    const out = r.update(frame(-60, -58));
    expect(out.minDb).toBeCloseTo(-62.8, 5);
    expect(out.maxDb - out.minDb).toBeCloseTo(35, 5);
  });

  it('clamps over-wide distributions to 80 dB width', () => {
    const r = new AutoRanger(-100, -20);
    const out = r.update(frame(-140, 10));
    expect(out.maxDb - out.minDb).toBeCloseTo(80, 5);
    expect(out.minDb).toBeCloseTo(-146.4, 5);
    expect(out.maxDb).toBeCloseTo(-66.4, 5);
  });

  it('puts a wide-spread noise median low in the range (144 regression)', () => {
    // Bins spread like real single-frame FFT noise (p5 ≈ median−11 dB).
    const a = new Float32Array(1024);
    for (let i = 0; i < 1024; i++) a[i] = -15 + (i % 100) * 0.22 - 5; // ≈ -20..1.8
    const sorted = Float32Array.from(a).sort();
    const median = sorted[Math.floor(0.5 * (a.length - 1))];
    const r = new AutoRanger(-100, -20);
    const out = r.update(a);
    const frac = (median - out.minDb) / (out.maxDb - out.minDb);
    expect(frac).toBeCloseTo(0.08, 2);
  });

  it('glides (EMA) toward new targets instead of snapping', () => {
    const r = new AutoRanger(-100, -20);
    r.update(frame(-80, -40)); // snap to [-84.32, -30.32]
    const stepped = r.update(frame(-40, 0)); // target [-44.32, 9.68], k=0.08
    expect(stepped.minDb).toBeCloseTo(-84.32 + 40 * 0.08, 5);
    expect(stepped.maxDb).toBeCloseTo(-30.32 + 40 * 0.08, 5);
  });

  it('empty bins leave the range untouched', () => {
    const r = new AutoRanger(-100, -20);
    expect(r.update(new Float32Array(0))).toEqual({ minDb: -100, maxDb: -20 });
  });
});
