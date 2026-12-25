import { describe, expect, it } from 'vitest';

import { formatHz } from './formatFreq';

describe('formatHz', () => {
  it('mhz auto-scales by magnitude (legacy default)', () => {
    expect(formatHz(14_205_000)).toBe('14.2050 MHz');
    expect(formatHz(1_090_000_000)).toBe('1.090000 GHz');
    expect(formatHz(7_000)).toBe('7.000 kHz');
    expect(formatHz(500)).toBe('500 Hz');
  });

  it('hz pins the unit', () => {
    expect(formatHz(14_205_000, 'hz')).toBe('14205000 Hz');
  });

  it('khz pins the unit', () => {
    expect(formatHz(14_205_000, 'khz')).toBe('14205.000 kHz');
  });
});
