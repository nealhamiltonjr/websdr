import { describe, expect, it } from 'vitest';

import { TraceAverager } from './averaging';

const f = (...vals: number[]) => new Float32Array(vals);

describe('TraceAverager', () => {
  it('none passes bins through untouched', () => {
    const a = new TraceAverager('none');
    const bins = f(1, 2, 3);
    expect(a.push(bins)).toBe(bins);
  });

  it('linear averages the last 4 frames', () => {
    const a = new TraceAverager('linear');
    a.push(f(0, 0));
    a.push(f(10, 20));
    a.push(f(20, 40));
    a.push(f(30, 60));
    // mean of [0,10,20,30] and [0,20,40,60], window full at 4
    expect(a.push(f(40, 80))).toEqual(f(25, 50));
  });

  it('exponential EMA converges toward the input', () => {
    const a = new TraceAverager('exponential', 0.5);
    expect(a.push(f(0, 100))).toEqual(f(0, 100));
    expect(a.push(f(100, 0))).toEqual(f(50, 50));
    expect(a.push(f(100, 0))).toEqual(f(75, 25));
  });

  it('resets when bin count changes', () => {
    const a = new TraceAverager('exponential', 0.5);
    a.push(f(10, 10));
    expect(a.push(f(20))).toEqual(f(20));
  });

  it('setParams resets state when params change', () => {
    const a = new TraceAverager('exponential', 0.5);
    a.push(f(100));
    a.setParams('none', 0.5);
    expect(a.push(f(5))).toEqual(f(5));
    a.setParams('exponential', 0.5);
    expect(a.push(f(5))).toEqual(f(5));
  });
});
