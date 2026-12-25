/** Unit tests for the REST client's pure helpers (vitest).
 *
 *  Covers the deep-link parser (the client side of the ADR-006 federation
 *  URL convention) and the Hz formatter.
 */
// @vitest-environment node

import { describe, expect, it } from 'vitest';
import {
  findDuplicateReceiver,
  formatHz,
  parseRemoteUrl,
  remoteEndpointOf,
  type ReceiverInfo,
} from './api';

describe('parseRemoteUrl — OpenWebRX deep links', () => {
  it('parses the canonical boomerthedog example end to end', () => {
    const p = parseRemoteUrl('http://boomerthedog.com:8073/#freq=3570000,mod=lsb,sql=-150');
    expect(p).not.toBeNull();
    expect(p!.sourceType).toBe('openwebrx_remote');
    expect(p!.sourceKwargs).toEqual({ url: 'http://boomerthedog.com:8073/#freq=3570000,mod=lsb,sql=-150' });
    expect(p!.freqHz).toBe(3_570_000);
    expect(p!.mod).toBe('lsb');
  });

  it('accepts bare host:port without a scheme', () => {
    const p = parseRemoteUrl('boomerthedog.com:8073/#freq=3570000,mod=lsb');
    expect(p).not.toBeNull();
    expect(p!.freqHz).toBe(3_570_000);
    expect(p!.mod).toBe('lsb');
  });

  it('accepts ws:// and wss:// URLs', () => {
    expect(parseRemoteUrl('ws://rx.example.com:8073/'))?.not.toBeNull();
    expect(parseRemoteUrl('wss://rx.example.com/'))?.not.toBeNull();
  });

  it('returns null for empty and garbage input', () => {
    expect(parseRemoteUrl('')).toBeNull();
    expect(parseRemoteUrl('   ')).toBeNull();
    expect(parseRemoteUrl('http://')).toBeNull();
    expect(parseRemoteUrl('not a url at all //')).toBeNull();
  });

  it('tolerates a hash without freq/mod and non-numeric freq', () => {
    const p = parseRemoteUrl('http://rx.example.com:8073/#unk=1');
    expect(p!.freqHz).toBeNull();
    expect(p!.mod).toBeNull();
    const q = parseRemoteUrl('http://rx.example.com/#freq=abc,mod=usb');
    expect(q!.freqHz).toBeNull();
    expect(q!.mod).toBe('usb');
  });

  it('keeps the full deep-link URL verbatim in kwargs', () => {
    const url = 'https://rx.example.org:8443/#freq=14074000,mod=usb,sql=-80';
    expect(parseRemoteUrl(url)!.sourceKwargs).toEqual({ url });
  });
});

describe('parseRemoteUrl — KiwiSDR', () => {
  it('splits host/port for kiwi sources (no deep-link convention)', () => {
    const p = parseRemoteUrl('http://rx.example.kiwisdr.com:8073/', 'kiwi');
    expect(p!.sourceType).toBe('kiwi');
    expect(p!.sourceKwargs).toEqual({ host: 'rx.example.kiwisdr.com', port: 8073 });
    expect(p!.freqHz).toBeNull();
    expect(p!.mod).toBeNull();
  });

  it('defaults kiwi port to 8073 when the URL has none', () => {
    const p = parseRemoteUrl('http://rx.example.kiwisdr.com/', 'kiwi');
    expect(p!.sourceKwargs).toEqual({ host: 'rx.example.kiwisdr.com', port: 8073 });
  });

  it('maps https to 443', () => {
    const p = parseRemoteUrl('https://rx.example.kiwisdr.com/', 'kiwi');
    expect(p!.sourceKwargs).toEqual({ host: 'rx.example.kiwisdr.com', port: 443 });
  });

  it('accepts a bare kiwi hostname', () => {
    const p = parseRemoteUrl('rx.example.kiwisdr.com', 'kiwi');
    expect(p!.sourceKwargs).toEqual({ host: 'rx.example.kiwisdr.com', port: 8073 });
  });
});

describe('duplicate receiver guard (slice-103)', () => {
  const info = (id: string, type: string, endpoint: string): ReceiverInfo =>
    ({
      receiver_id: id,
      center_freq: 0,
      sample_rate: 0,
      mode: 'USB',
      source: { type, label: endpoint, sampleRate: 0, endpoint },
    }) as ReceiverInfo;

  it('canonicalizes endpoints for both kinds', () => {
    expect(remoteEndpointOf(parseRemoteUrl('http://RX.Example.com:8073/', 'kiwi')!)).toBe(
      'rx.example.com:8073',
    );
    expect(
      remoteEndpointOf(parseRemoteUrl('http://sdr.example.com:8073/#freq=7100000')!),
    ).toBe('sdr.example.com:8073');
  });

  it('finds an existing receiver for the same endpoint+type', () => {
    const list = [
      info('rx-1', 'kiwi', 'sdr.example.com:8073'),
      info('rx-2', 'openwebrx_remote', 'other.example.com:8073'),
    ];
    const p = parseRemoteUrl('http://sdr.example.com:8073/', 'kiwi')!;
    expect(findDuplicateReceiver(list, p)?.receiver_id).toBe('rx-1');
    // Same endpoint, different protocol type -> not a duplicate.
    const p2 = parseRemoteUrl('http://sdr.example.com:8073/')!;
    expect(findDuplicateReceiver(list, p2)).toBeNull();
  });
});

describe('formatHz', () => {
  it('formats across the decades', () => {
    expect(formatHz(3_570_000)).toBe('3.5700 MHz');
    expect(formatHz(14_205_000)).toBe('14.2050 MHz');
    expect(formatHz(1_090_000_000)).toBe('1.090 GHz');
    expect(formatHz(12_500)).toBe('12.5 kHz');
    expect(formatHz(500)).toBe('500 Hz');
  });
});
