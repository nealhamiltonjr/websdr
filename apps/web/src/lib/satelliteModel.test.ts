/** Tests for the satellite panel model layer (slice-86). */
import { describe, expect, it } from 'vitest';

import {
  buildJobRequest,
  buildPassesRequest,
  formatDoppler,
  formatPassTime,
  ISS_EXAMPLE,
  loadObserver,
  mhzToHz,
  parseTleText,
  saveObserver,
  validateObserver,
  type ObserverLocation,
} from './satelliteModel';

class FakeStorage {
  private map = new Map<string, string>();
  getItem(k: string): string | null {
    return this.map.get(k) ?? null;
  }
  setItem(k: string, v: string): void {
    this.map.set(k, v);
  }
}

const OBS: ObserverLocation = { lat: 52.2, lon: 0.12, alt_m: 25 };

describe('parseTleText', () => {
  it('parses a bare line pair', () => {
    const { tle1, tle2 } = parseTleText(`${ISS_EXAMPLE.tle1}\n${ISS_EXAMPLE.tle2}`);
    expect(tle1).toBe(ISS_EXAMPLE.tle1);
    expect(tle2).toBe(ISS_EXAMPLE.tle2);
  });

  it('parses a name line + pair (with CRLF and blank lines)', () => {
    const text = `\r\nISS (ZARYA)\r\n${ISS_EXAMPLE.tle1}\r\n${ISS_EXAMPLE.tle2}\r\n`;
    const { tle1 } = parseTleText(text);
    expect(tle1.startsWith('1 25544U')).toBe(true);
  });

  it('rejects garbage and truncated lines', () => {
    expect(() => parseTleText('hello world')).toThrow(/starting with/);
    expect(() => parseTleText('1 short\n2 also short')).toThrow(/truncated/);
  });
});

describe('observer', () => {
  it('validates ranges', () => {
    expect(validateObserver(OBS)).toBeNull();
    expect(validateObserver({ ...OBS, lat: 91 })).toMatch(/Latitude/);
    expect(validateObserver({ ...OBS, lon: -181 })).toMatch(/Longitude/);
    expect(validateObserver({ ...OBS, alt_m: Number.NaN })).toMatch(/Altitude/);
  });

  it('round-trips through storage and falls back on corruption', () => {
    const storage = new FakeStorage();
    saveObserver(OBS, storage);
    expect(loadObserver(storage)).toEqual(OBS);
    storage.setItem('owrx-sat-observer', '{not json');
    expect(loadObserver(storage).lat).toBe(51.5); // Greenwich default
    storage.setItem('owrx-sat-observer', JSON.stringify({ lat: 999, lon: 0, alt_m: 0 }));
    expect(loadObserver(storage).lat).toBe(51.5);
    expect(loadObserver(null).lon).toBe(-0.12);
  });
});

describe('request builders', () => {
  it('builds a passes request with optional downlink', () => {
    const body = buildPassesRequest({
      tle1: ISS_EXAMPLE.tle1,
      tle2: ISS_EXAMPLE.tle2,
      observer: OBS,
      downlinkMhz: 137.62,
      name: 'ISS (ZARYA)',
    });
    expect(body.lat).toBe(52.2);
    expect(body.downlink_hz).toBe(137_620_000);
    expect(body.min_elevation_deg).toBe(10);
  });

  it('omits downlink when unset/invalid', () => {
    const body = buildPassesRequest({
      tle1: ISS_EXAMPLE.tle1,
      tle2: ISS_EXAMPLE.tle2,
      observer: OBS,
    });
    expect('downlink_hz' in body).toBe(false);
    expect(mhzToHz(0)).toBeNull();
    expect(mhzToHz(Number.NaN)).toBeNull();
    expect(mhzToHz(undefined)).toBeNull();
  });

  it('builds a job request with receiver + rolls, no hours', () => {
    const body = buildJobRequest({
      tle1: ISS_EXAMPLE.tle1,
      tle2: ISS_EXAMPLE.tle2,
      observer: OBS,
      receiverId: 'rx-default',
      preRollS: 60,
      postRollS: 45,
    });
    expect(body.receiver_id).toBe('rx-default');
    expect(body.pre_roll_s).toBe(60);
    expect(body.post_roll_s).toBe(45);
    expect('hours' in body).toBe(false);
  });
});

describe('formatting', () => {
  it('formats doppler with sign and kHz', () => {
    expect(formatDoppler(3100)).toContain('+3.1 kHz');
    expect(formatDoppler(-2400)).toContain('2.4 kHz');
    expect(formatDoppler(null)).toBe('—');
  });

  it('formats pass times and passes garbage through', () => {
    const s = formatPassTime('2026-12-26T02:05:30.302096+00:00');
    expect(s).toContain('26');
    expect(s).toContain('Dec');
    expect(formatPassTime('not-a-date')).toBe('not-a-date');
  });
});
