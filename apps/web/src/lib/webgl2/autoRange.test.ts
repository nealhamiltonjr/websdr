// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { AutoRanger } from './autoRange';

/** 1024 bins: 1000 at `floor`, 24 at `peak`. */
function frame(floor: number, peak: number): Float32Array {
  const a = new Float32Array(1024).fill(floor);
  a.fill(peak, 1000);
  return a;
}

describe('AutoRanger (slice-131)', () => {
  it('first update snaps to [p5-4, p99+4]', () => {
    const r = new AutoRanger(-100, -20);
    const out = r.update(frame(-80, -40));
    expect(out.minDb).toBeCloseTo(-84, 5);
    expect(out.maxDb).toBeCloseTo(-36, 5);
  });

  it('expands narrow distributions to the 30 dB minimum width', () => {
    const r = new AutoRanger(-100, -20);
    const out = r.update(frame(-60, -58));
    expect(out.maxDb - out.minDb).toBeCloseTo(30, 5);
  });

  it('clamps over-wide distributions to 90 dB', () => {
    const r = new AutoRanger(-100, -20);
    const out = r.update(frame(-140, 10));
    expect(out.maxDb - out.minDb).toBeCloseTo(90, 5);
  });

  it('glides (EMA) toward new targets instead of snapping', () => {
    const r = new AutoRanger(-100, -20);
    r.update(frame(-80, -40)); // snap to [-84, -36]
    const stepped = r.update(frame(-40, 0)); // target [-44, 4], k=0.08
    expect(stepped.minDb).toBeCloseTo(-84 + 40 * 0.08, 5);
    expect(stepped.maxDb).toBeCloseTo(-36 + 40 * 0.08, 5);
  });

  it('empty bins leave the range untouched', () => {
    const r = new AutoRanger(-100, -20);
    expect(r.update(new Float32Array(0))).toEqual({ minDb: -100, maxDb: -20 });
  });
});
