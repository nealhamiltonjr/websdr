/** Tests for connection-status presentation mapping (slice-99). */
import { describe, expect, it } from 'vitest';

import {
  connectionDetail,
  connectionDot,
  connectionDotClass,
  connectionLabel,
} from './connectionStatus';

describe('connectionDot', () => {
  it('maps server states to dots', () => {
    expect(connectionDot('streaming')).toBe('live');
    expect(connectionDot('stale')).toBe('stale');
    expect(connectionDot('error')).toBe('error');
    expect(connectionDot('idle')).toBe('idle');
    expect(connectionDot(undefined)).toBe('idle');
    expect(connectionDot('something-new')).toBe('idle');
  });

  it('labels and colours every state', () => {
    expect(connectionLabel('streaming')).toBe('Live');
    expect(connectionLabel('stale')).toContain('Stale');
    expect(connectionLabel('error')).toBe('Connection error');
    expect(connectionLabel(null)).toBe('Idle');
    expect(connectionDotClass('streaming')).toContain('emerald');
    expect(connectionDotClass('error')).toContain('rose');
  });

  it('composes detail + retry countdown (slice-161)', () => {
    expect(
      connectionDetail({
        state: 'stale',
        detail: 'waiting for first frames — stage: handshake for 12s',
        reconnect: { attempt: 2, next_in_s: 7.2 },
      }),
    ).toBe('waiting for first frames — stage: handshake for 12s · Reconnecting — attempt 2 in 8s');
    expect(connectionDetail({ state: 'stale', error: 'boom' })).toBe('boom');
    expect(connectionDetail({ state: 'stale' })).toContain('stalled');
    expect(connectionDetail({ state: 'streaming' })).toBe('');
    expect(connectionDetail(null)).toBe('');
  });
});
