/** Render worker — OffscreenCanvas + Web Worker thread-off (slice-11).
 *
 *  Architecture (per ARCHITECTURE.md Pillar 2 — "render thread-off"):
 *    Main thread                    Worker thread
 *    ----------                     -------------
 *    WaterfallViz                   RenderHost
 *      ├ canvas.transferControlToOffscreen()
 *      └ worker.postMessage({init})
 *                                    ├ new WaterfallRenderer(offscreen)
 *                                    └ RenderHost.subscribe
 *      └ worker.postMessage({fft})
 *                                    ├ RenderHost.pushFrame
 *                                    └ pushFrame + renderNow → present
 *      └ worker.postMessage({resize})
 *                                    └ renderer.resize()
 *      └ worker.postMessage({dispose})
 *                                    └ renderer.dispose() + close()
 *
 *  Falls back gracefully when OffscreenCanvas isn't supported (Safari iOS):
 *  WaterfallViz detects `canvas.transferControlToOffscreen` and uses the
 *  main-thread WaterfallRenderer when it's missing — the API is identical.
 *
 *  Message protocol (postMessage):
 *    - init:     { kind: 'init', canvas, config } — transfer canvas, build renderer
 *    - fft:      { kind: 'fft', bins: Float32Array, centerFreq, sampleRate } — push frame
 *    - overlays: { kind: 'overlays', overlays } — crosshair/tuned/passband (slice-98)
 *    - resize:   { kind: 'resize', width, height } — update canvas size
 *    - dispose:  { kind: 'dispose' } — cleanup
 *
 *  The FFT bins are transferred (zero-copy) so the worker doesn't need to
 *  copy megabytes per second of FFT data.
 */

/// <reference lib="webworker" />

import type { VizOverlays } from '../lib/webgl2/overlay';
import { WaterfallRenderer } from '../lib/webgl2/WaterfallRenderer';
import type { HistoryRow, WaterfallRendererConfig } from '../lib/webgl2/WaterfallRenderer';

// ---------------------------------------------------------------------------
// Wire protocol — the message types both threads agree on.
// ---------------------------------------------------------------------------

export type RenderWorkerMessage =
  | { kind: 'init'; canvas: OffscreenCanvas; config: WaterfallRendererConfig }
  | { kind: 'hydrate'; frames: HistoryRow[] }
  | { kind: 'fft'; bins: Float32Array; centerFreq: number; sampleRate: number }
  | { kind: 'overlays'; overlays: VizOverlays }
  | { kind: 'view'; lo: number; hi: number }
  | { kind: 'resize'; width: number; height: number }
  | { kind: 'dispose' };

export type RenderWorkerCommand = RenderWorkerMessage & {
  /** postMessage transfer list convention: canvas on init, bins on fft. */
  __transfer?: Transferable[];
};

// ---------------------------------------------------------------------------
// RenderHost — worker-side state machine.
// ---------------------------------------------------------------------------

class RenderHost {
  private renderer: WaterfallRenderer | null = null;

  init(canvas: OffscreenCanvas, config: WaterfallRendererConfig): void {
    if (this.renderer) {
      this.renderer.dispose();
      this.renderer = null;
    }
    // The WaterfallRenderer accepts an HTMLCanvasElement | OffscreenCanvas;
    // both expose the WebGL2 rendering context the same way.
    this.renderer = new WaterfallRenderer(canvas as unknown as HTMLCanvasElement, config);
  }

  pushFrame(bins: Float32Array, centerFreq: number, sampleRate: number): void {
    if (!this.renderer) return;
    // Build a partial FFTFrame — the renderer only uses bins, centerFreq,
    // and sampleRate; the other fields (receiverId, timestamp, minDb,
    // maxDb) are stamped to sentinel values since the worker doesn't
    // need them for rendering.
    // Slice-127: render synchronously instead of RAF-hopping — worker
    // RAF can be throttled for offscreen canvases, which starved
    // waterfall updates (history stuck near-empty while frames flowed).
    this.renderer.pushFrame({
      receiverId: 'worker',
      timestamp: 0,
      bins,
      centerFreq,
      sampleRate,
      seq: 0,
      sampleIndex: 0,
      minDb: 0,
      maxDb: 0,
    });
    this.renderer.renderNow();
  }

  setOverlays(overlays: VizOverlays): void {
    this.renderer?.setOverlays(overlays);
  }

  resize(width: number, height: number): void {
    if (!this.renderer) return;
    // Force the renderer's backing store to the requested size.
    const canvas = this.renderer.canvas as unknown as OffscreenCanvas;
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    // resize() also re-asserts the GL viewport to match the new size.
    this.renderer.resize();
    this.renderer.renderNow(); // resizing clears the canvas (slice-143)
  }

  dispose(): void {
    this.renderer?.dispose();
    this.renderer = null;
  }

  /** Slice-135: seed history from the session frame ring (remount). */
  hydrate(frames: HistoryRow[]): void {
    this.renderer?.hydrate(frames);
  }

  /** Slice-138: visible sub-window (zoom/pan). */
  setView(lo: number, hi: number): void {
    this.renderer?.setViewWindow({ lo, hi });
  }
}

const host = new RenderHost();

self.onmessage = (ev: MessageEvent<RenderWorkerMessage>) => {
  const msg = ev.data;
  if (!msg || typeof msg !== 'object') return;
  switch (msg.kind) {
    case 'init':
      host.init(msg.canvas, msg.config);
      break;
    case 'fft':
      host.pushFrame(msg.bins, msg.centerFreq, msg.sampleRate);
      break;
    case 'hydrate':
      host.hydrate(msg.frames);
      break;
    case 'overlays':
      host.setOverlays(msg.overlays);
      break;
    case 'view':
      host.setView(msg.lo, msg.hi);
      break;
    case 'resize':
      host.resize(msg.width, msg.height);
      break;
    case 'dispose':
      host.dispose();
      self.close();
      break;
  }
};

// Type-narrow the global for the worker scope.
export type { RenderHost };
