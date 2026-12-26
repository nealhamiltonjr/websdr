// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { computePanelSizes, type PanelSizeSpec } from './autoScaleLayout';

function spec(id: string, minW: number, minH: number, prefW: number, prefH: number): PanelSizeSpec {
  return { id, minWidth: minW, minHeight: minH, preferredWidth: prefW, preferredHeight: prefH };
}

describe('computePanelSizes (slice-135)', () => {
  it('grants preferred sizes when space allows', () => {
    const out = computePanelSizes(1600, 900, [
      spec('a', 480, 240, 720, 400),
      spec('b', 288, 108, 480, 180),
    ]);
    expect(out.get('a')).toEqual({ width: 720, height: 400 });
    expect(out.get('b')).toEqual({ width: 480, height: 180 });
  });

  it('shrinks proportionally when preferred total overflows', () => {
    const out = computePanelSizes(800, 600, [
      spec('a', 100, 100, 1000, 500),
      spec('b', 100, 100, 1000, 500),
    ]);
    expect(out.get('a')?.width).toBe(400);
    expect(out.get('b')?.width).toBe(400);
  });

  it('never goes below minima even if they overflow the container', () => {
    const out = computePanelSizes(300, 200, [
      spec('a', 480, 240, 720, 400),
      spec('b', 480, 240, 720, 400),
    ]);
    expect(out.get('a')?.width).toBe(480);
    expect(out.get('b')?.width).toBe(480);
    expect(out.get('a')?.height).toBe(240);
  });

  it('min-clamped panels push the deficit onto unclamped ones', () => {
    // total pref 2000 > 1000 available; 'a' clamps at its 600 min,
    // 'b' absorbs the rest (400) instead of scaling to 500.
    const out = computePanelSizes(1000, 1000, [
      spec('a', 600, 100, 1000, 100),
      spec('b', 100, 100, 1000, 100),
    ]);
    expect(out.get('a')?.width).toBe(600);
    expect(out.get('b')?.width).toBe(400);
  });

  it('empty spec list → empty map', () => {
    expect(computePanelSizes(800, 600, []).size).toBe(0);
  });
});
