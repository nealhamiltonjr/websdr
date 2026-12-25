/** Regression tests for attachCrosshair (slice-98).
 *
 *  Bug: WaterfallViz's worker-mode stub renderer had no setOverlays,
 *  and attachCrosshair called it unconditionally at mount — every
 *  worker-mode waterfall crashed with "setOverlays is not a function"
 *  when a pane was spawned via Quick connect. These fakes speak the
 *  CrosshairRenderer/session contracts attachCrosshair actually uses.
 */
import { describe, expect, it, vi } from 'vitest';

import type { ReceiverSession } from '../sessions/ReceiverSession';
import { Subject } from '../lib/subject';
import { attachCrosshair, type CrosshairRenderer } from './crosshair';
import type { VizOverlays } from '../lib/webgl2/overlay';

class FakeCanvas {
  clientWidth = 1000;
  clientHeight = 400;
  offsetLeft = 0;
  offsetTop = 0;
  private listeners = new Map<string, (ev: unknown) => void>();

  addEventListener(type: string, fn: (ev: unknown) => void): void {
    this.listeners.set(type, fn);
  }
  removeEventListener(type: string): void {
    this.listeners.delete(type);
  }
  fire(type: string, ev: unknown): void {
    this.listeners.get(type)?.(ev);
  }
}

function fakeChip(): HTMLElement {
  return {
    style: {},
    textContent: '',
    offsetWidth: 120,
  } as unknown as HTMLElement;
}

function fakeSession() {
  const cursorStream = new Subject<{ hz: number | null; sourceVizId: string } | null>();
  const metadataStream = new Subject<never>();
  const setCursor = vi.fn();
  const session = {
    id: 'rx-test',
    getCurrentMetadata: () => null,
    getCursor: () => null,
    cursorStream,
    metadataStream,
    setCursor,
  } as unknown as ReceiverSession;
  return { session, setCursor };
}

const AXIS = { centerHz: 14_200_000, sampleRateHz: 2_400_000 };

describe('attachCrosshair (slice-98 regression)', () => {
  it('does not throw at mount when the renderer has no setOverlays', () => {
    const canvas = new FakeCanvas();
    const { session, setCursor } = fakeSession();
    const renderer: CrosshairRenderer = { getAxis: () => AXIS }; // no setOverlays — the crashing stub shape
    const chip = fakeChip();
    let detach: (() => void) | undefined;
    expect(() => {
      detach = attachCrosshair({
        canvas: canvas as unknown as HTMLCanvasElement,
        chip,
        renderer,
        session,
        vizId: 'waterfall-1',
      });
    }).not.toThrow();
    // Mouse at canvas centre → session cursor publishes at centerHz.
    canvas.fire('mousemove', { offsetX: 500, offsetY: 10 });
    expect(setCursor).toHaveBeenCalledWith(14_200_000, 'waterfall-1');
    expect(chip.textContent).toContain('MHz');
    detach?.();
  });

  it('forwards overlays when the renderer supports them', () => {
    const canvas = new FakeCanvas();
    const { session } = fakeSession();
    const seen: VizOverlays[] = [];
    const renderer: CrosshairRenderer = {
      getAxis: () => AXIS,
      setOverlays: (ov) => seen.push(ov),
    };
    const detach = attachCrosshair({
      canvas: canvas as unknown as HTMLCanvasElement,
      chip: fakeChip(),
      renderer,
      session,
      vizId: 'waterfall-2',
    });
    // Initial paint at attach, then local hover.
    expect(seen.length).toBeGreaterThanOrEqual(1);
    expect(seen[0].cursorHz).toBeNull();
    canvas.fire('mousemove', { offsetX: 750, offsetY: 10 });
    const last = seen[seen.length - 1];
    expect(last.cursorHz).toBeCloseTo(14_200_000 + 0.25 * 2_400_000, 3);
    detach();
  });
});
