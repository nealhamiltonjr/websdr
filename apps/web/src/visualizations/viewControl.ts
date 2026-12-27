/** attachViewControl — wheel-tune / wheel-zoom / drag-pan for scope
 *  canvases (slice-138 zoom/pan; slice-149 wheel fine-tuning).
 *
 *  Gestures (chosen to not fight click-to-tune):
 *    - wheel: fine-tune frequency (host.tune), steps of the
 *      mode's tuneStepHz — click sets coarse, wheel nudges in
 *    - ctrl/meta+wheel: zoom around the cursor (pinch gestures
 *      arrive as ctrl+wheel in browsers)
 *    - shift-drag / alt-drag / middle-drag: pan
 *    - double-click: reset to the full span
 *  Crosshair click-to-tune ignores clicks with shift/alt/meta held.
 */

import {
  FULL_VIEW,
  panViewBy,
  zoomViewAt,
  type ViewWindow,
} from '../lib/viewWindow';

export interface ViewControlHost {
  getView: () => ViewWindow;
  setView: (v: ViewWindow) => void;
  /** Slice-149: wheel fine-tune — (cursor fraction, signed notches;
   *  positive = frequency up). Omit to make plain wheel zoom. */
  tune?: (frac: number, steps: number) => void;
}

export function attachViewControl(
  canvas: HTMLCanvasElement,
  host: ViewControlHost,
): () => void {
  let panStart: { x: number; view: ViewWindow } | null = null;

  const onWheel = (ev: WheelEvent) => {
    ev.preventDefault();
    const frac =
      canvas.clientWidth > 0 ? ev.offsetX / canvas.clientWidth : 0.5;
    const step = ev.deltaMode === 1 ? ev.deltaY * 16 : ev.deltaY;
    if (host.tune && !ev.ctrlKey && !ev.metaKey) {
      const notches = Math.max(1, Math.min(5, Math.round(Math.abs(step) / 120)));
      host.tune(frac, (step < 0 ? 1 : -1) * notches);
      return;
    }
    const factor = step < 0 ? 1.25 : 1 / 1.25;
    host.setView(zoomViewAt(host.getView(), frac, factor));
  };

  const onMouseDown = (ev: MouseEvent) => {
    if (ev.shiftKey || ev.altKey || ev.button === 1) {
      panStart = { x: ev.offsetX, view: host.getView() };
      ev.preventDefault();
    }
  };

  const onMouseMove = (ev: MouseEvent) => {
    if (!panStart) return;
    const dx = ev.offsetX - panStart.x;
    const w = canvas.clientWidth || 1;
    const viewWidth = panStart.view.hi - panStart.view.lo;
    // Drag right → window moves toward lower frequencies.
    host.setView(panViewBy(panStart.view, (-dx / w) * viewWidth));
  };

  const onMouseUp = () => {
    panStart = null;
  };

  const onDblClick = () => {
    host.setView(FULL_VIEW);
  };

  canvas.addEventListener('wheel', onWheel, { passive: false });
  canvas.addEventListener('mousedown', onMouseDown);
  canvas.addEventListener('mousemove', onMouseMove);
  canvas.addEventListener('mouseup', onMouseUp);
  canvas.addEventListener('mouseleave', onMouseUp);
  canvas.addEventListener('dblclick', onDblClick);

  return () => {
    canvas.removeEventListener('wheel', onWheel);
    canvas.removeEventListener('mousedown', onMouseDown);
    canvas.removeEventListener('mousemove', onMouseMove);
    canvas.removeEventListener('mouseup', onMouseUp);
    canvas.removeEventListener('mouseleave', onMouseUp);
    canvas.removeEventListener('dblclick', onDblClick);
  };
}
