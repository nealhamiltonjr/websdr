import { describe, expect, it } from 'vitest';
import { bandPowerDb, fullScaleRefDb } from './signalLevel';

describe('bandPowerDb', () => {
  const bins = [-100, -100, 0, 0, -100, -100, -100, -100];

  it('adds power, not dB', () => {
    expect(bandPowerDb(bins, 4000, 8000, 2000, 4000)).toBeCloseTo(3.01, 1);
  });

  it('ignores signals outside the passband', () => {
    expect(bandPowerDb(bins, 4000, 8000, 5000, 7000)).toBeCloseTo(-97, 0);
  });

  it('returns null outside the span', () => {
    expect(bandPowerDb(bins, 4000, 8000, 9000, 10000)).toBeNull();
  });

  it('matches the measured full-scale reference', () => {
    expect(fullScaleRefDb(1024)).toBeCloseTo(46.2, 1);
    expect(fullScaleRefDb(4096)).toBeCloseTo(58.24, 1);
  });
});
