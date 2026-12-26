// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { gridCell4, gridToLatLon } from './maidenhead';

describe('maidenhead (slice-139)', () => {
  it('maps known cells to centres', () => {
    // JO22: field JO → lon 8..12E? J=9*20-180=0 +2*2+1=5? verify by construction:
    // J(9)*20-180 = 0, +2*2=4, centre +1 → 5. O(14)*10-90=50, +2, +0.5 → 52.5
    expect(gridToLatLon('JO22')).toEqual({ lat: 52.5, lon: 5 });
    // IO91 (London-ish): I(8)*20-180=-20 +9*2+1 = -1; O(14)*10-90=50+1+0.5=51.5
    expect(gridToLatLon('IO91')).toEqual({ lat: 51.5, lon: -1 });
    // AA00 corner cell: lon -180+0+1, lat -90+0+0.5
    expect(gridToLatLon('AA00')).toEqual({ lat: -89.5, lon: -179 });
  });

  it('folds 6-char locators to the 4-char cell', () => {
    expect(gridCell4('jo22nf')).toBe('JO22');
    expect(gridToLatLon('JO22NF')).toEqual(gridToLatLon('JO22'));
  });

  it('rejects garbage', () => {
    for (const bad of ['', 'JO', 'ZZ99', 'J02A', 'JO2', '1234']) {
      expect(gridCell4(bad)).toBeNull();
      expect(gridToLatLon(bad)).toBeNull();
    }
  });
});
