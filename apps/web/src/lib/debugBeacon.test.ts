import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  flushClientDebug,
  formatLogTime,
  reportClientEvent,
  resetDebugBeaconCache,
} from './debugBeacon';

describe('debugBeacon', () => {
  afterEach(() => {
    resetDebugBeaconCache();
    vi.restoreAllMocks();
  });

  it('batches queued events into one POST to the client-events endpoint', () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    reportClientEvent('error', 'window', 'boom', { lineno: 42 });
    reportClientEvent('info', 'worker', 'hello');
    flushClientDebug();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/debug/client-events');
    const body = JSON.parse(init.body as string) as { events: Array<Record<string, unknown>> };
    expect(body.events).toHaveLength(2);
    expect(body.events[0]).toMatchObject({ level: 'error', component: 'window', message: 'boom' });
    expect(body.events[1]).toMatchObject({ level: 'info', component: 'worker', message: 'hello' });
  });

  it('flushes with keepalive and clears the queue', () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    reportClientEvent('warning', 'console', 'careful');
    flushClientDebug();
    flushClientDebug(); // queue already drained — no second POST

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.keepalive).toBe(true);
    expect(init.method).toBe('POST');
  });

  it('formats log timestamps compactly (slice-101)', () => {
    const s = formatLogTime('2026-12-25T19:06:58.656997+00:00');
    expect(s).toMatch(/^\d{2}:\d{2}:\d{2}\.\d{3}$/);
    expect(formatLogTime('not-a-date')).toBe('not-a-date');
  });

  it('survives a failing fetch without throwing', () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockRejectedValue(new Error('network down')),
    );
    expect(() => {
      reportClientEvent('error', 'window', 'boom');
      flushClientDebug();
    }).not.toThrow();
  });
});
