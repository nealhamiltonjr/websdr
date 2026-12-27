// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { apertureHit } from './apertureDrag';

describe('apertureHit (slice-157)', () => {
  // Passband 0.4..0.6 of a 1000px canvas.
  it('classifies centre as move', () => {
    expect(apertureHit(0.5, 0.4, 0.6, 1000)).toBe('move');
    expect(apertureHit(0.45, 0.4, 0.6, 1000)).toBe('move');
  });

  it('classifies near-edge as left/right when wide enough', () => {
    expect(apertureHit(0.402, 0.4, 0.6, 1000)).toBe('left');
    expect(apertureHit(0.598, 0.4, 0.6, 1000)).toBe('right');
  });

  it('outside the band is null', () => {
    expect(apertureHit(0.2, 0.4, 0.6, 1000)).toBeNull();
    expect(apertureHit(0.8, 0.4, 0.6, 1000)).toBeNull();
  });

  it('narrow bands fall back to move-only (no edge ambiguity)', () => {
    // 10px wide band on 1000px canvas: edges within tolerance of each
    // other — centre drag still works, edge classification disabled.
    expect(apertureHit(0.505, 0.5, 0.51, 1000)).toBe('move');
    expect(apertureHit(0.2, 0.5, 0.51, 1000)).toBeNull();
  });

  it('press just below the band (at the carrier) still grabs it', () => {
    // USB: carrier at frac 0.5, band starts at 0.50006 (150 Hz up).
    expect(apertureHit(0.5, 0.50006, 0.50119, 1312)).toBe('move');
    expect(apertureHit(0.45, 0.50006, 0.50119, 1312)).toBeNull();
  });
});
