/** Tests for connection-status presentation mapping (slice-99). */
import { describe, expect, it } from 'vitest';

import { connectionDot, connectionDotClass, connectionLabel } from './connectionStatus';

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
});
