/** WaterfallRenderer — WebGL2 scrolling waterfall.
 *
 *  Architecture (slice-1):
 *    - History buffer: a Uint8Array on the CPU side (historyRows × binCount × 4 bytes RGBA).
 *      Each frame: shift the buffer down by 1 row, write the new FFT bins to row 0
 *      (mapped through dBFS → 0..255 via the colormap LUT).
 *    - History texture: upload the CPU buffer to a GL texture each frame via
 *      gl.texSubImage2D.
 *    - Color LUT: precomputed 256×1 RGBA8 texture for each colormap.
 *    - Render: fullscreen-triangle vertex shader, fragment shader samples the
 *      history texture (R channel = bin value 0..255) and uses it as the U
 *      coordinate to look up the colormap LUT.
 *
 *  Y axis: row 0 (newest) at the TOP. In WebGL convention, the bottom-left is
 *  (0,0), so we flip Y in the fragment shader (sample with 1 - v_uv.y).
 *
 *  DPR-aware: canvas backing store = clientWidth * devicePixelRatio.
 */

import type { FFTFrame } from '../../sessions/ReceiverSession';
import { OverlayRenderer, EMPTY_OVERLAYS, type VizOverlays } from './overlay';
import { AutoRanger } from './autoRange';
import { EMPTY_DB } from './historyShift';
import type { FreqAxis } from '../../visualizations/freqAxis';
import {
  FULL_VIEW,
  visibleAxis,
  type ViewWindow,
} from '../viewWindow';

export type HistoryRow = Pick<FFTFrame, 'bins' | 'centerFreq' | 'sampleRate'>;

export interface WaterfallRendererConfig {
  minDb: number;
  maxDb: number;
  colorMap: 'radio' | 'viridis' | 'turbo' | 'grayscale' | 'jet';
  historyRows: number;
  /** Slice-131: glide the displayed range toward recent frame levels. */
  autoRange?: boolean;
}

const VERT_SRC = `#version 300 es
layout(location = 0) in vec2 a_pos;
out vec2 v_uv;
void main() {
  // a_pos in [-1, 1]. Map to UV [0, 1].
  v_uv = a_pos * 0.5 + 0.5;
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`;

const FRAG_SRC = `#version 300 es
precision highp float;
in vec2 v_uv;
out vec4 outColor;
uniform sampler2D u_history;
uniform sampler2D u_lut;
uniform float u_fill;
uniform vec2 u_view;
void main() {
  // Newest row is at row 0 of the history texture (top of the buffer).
  // WebGL textures have origin at bottom-left, so v_uv.y=0 is the BOTTOM of
  // the displayed quad. We want the newest at the TOP of the display, so flip:
  // u_fill (slice-131) stretches the written rows to full height while
  // the history is still filling (rowsWritten/historyRows).
  vec2 uv = vec2(mix(u_view.x, u_view.y, v_uv.x), (1.0 - v_uv.y) * u_fill);
  float v = texture(u_history, uv).r;
  // LUT is 256x1; sample at (v, 0.5).
  outColor = texture(u_lut, vec2(v, 0.5));
}
`;

// --- Colormap generators (256 entries each, returned as Uint8Array RGBA) ---

function lutViridis(): Uint8Array {
  // Approximation of the Viridis colormap. Pre-computed for performance.
  // Source: matplotlib's _viridis_data, sampled at 256 points.
  return buildLut((t) => {
    // 5-stop interpolation. Stops from matplotlib viridis:
    // #440154 #414487 #2a788e #22a884 #7ad151 #fde725
    const stops = [
      [0.267, 0.005, 0.329],
      [0.282, 0.140, 0.457],
      [0.254, 0.265, 0.530],
      [0.207, 0.372, 0.483],
      [0.163, 0.471, 0.558],
      [0.128, 0.566, 0.551],
      [0.135, 0.659, 0.418],
      [0.267, 0.749, 0.441],
      [0.478, 0.821, 0.318],
      [0.741, 0.873, 0.298],
      [0.993, 0.912, 0.130],
    ];
    const idx = t * (stops.length - 1);
    const i = Math.floor(idx);
    const f = idx - i;
    const a = stops[i];
    const b = stops[Math.min(i + 1, stops.length - 1)];
    return [lerp(a[0], b[0], f), lerp(a[1], b[1], f), lerp(a[2], b[2], f)];
  });
}

function lutTurbo(): Uint8Array {
  // Approximation of the Turbo colormap (Google's improved jet).
  return buildLut((t) => {
    // Polynomial approximation of Turbo. Source: Google's turbo_colormap.cpp.
    const r = Math.max(0, Math.min(1, 1.5 - Math.abs(4.0 * t - 3.0)));
    const g = Math.max(0, Math.min(1, 1.5 - Math.abs(4.0 * t - 2.0)));
    const b = Math.max(0, Math.min(1, 1.5 - Math.abs(4.0 * t - 1.0)));
    // Boost saturation a touch — Turbo is brighter than this naive triangle.
    return [Math.min(1, r * 1.2), Math.min(1, g * 1.2), Math.min(1, b * 1.2)];
  });
}

function lutGrayscale(): Uint8Array {
  return buildLut((t) => [t, t, t]);
}

function lutJet(): Uint8Array {
  return buildLut((t) => {
    let r = 0,
      g = 0,
      b = 0;
    if (t < 0.25) {
      b = 0.5 + t * 2.0 * 0.5;
    } else if (t < 0.5) {
      b = 1.0;
      g = (t - 0.25) * 4.0;
    } else if (t < 0.75) {
      g = 1.0;
      r = (t - 0.5) * 4.0;
    } else {
      r = 1.0;
      b = 1.0 - (t - 0.75) * 4.0;
    }
    return [r, g, b];
  });
}

function buildLut(fn: (t: number) => [number, number, number]): Uint8Array {
  const out = new Uint8Array(256 * 4);
  for (let i = 0; i < 256; i++) {
    const t = i / 255;
    const [r, g, b] = fn(t);
    out[i * 4 + 0] = Math.max(0, Math.min(255, Math.round(r * 255)));
    out[i * 4 + 1] = Math.max(0, Math.min(255, Math.round(g * 255)));
    out[i * 4 + 2] = Math.max(0, Math.min(255, Math.round(b * 255)));
    out[i * 4 + 3] = 255;
  }
  return out;
}

function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t;
}

export function colormapLut(name: WaterfallRendererConfig['colorMap']): Uint8Array {
  switch (name) {
    case 'viridis':
      return lutViridis();
    case 'turbo':
      return lutTurbo();
    case 'radio': {
      // Near-black floor, so only signals carry colour.
      const stops = [
        [0, 2, 5, 14], [0.22, 6, 18, 44], [0.42, 12, 66, 110], [0.6, 22, 160, 160],
        [0.76, 120, 215, 140], [0.88, 250, 215, 70], [1, 255, 252, 235],
      ];
      const lut = new Uint8Array(256 * 4);
      for (let i = 0; i < 256; i++) {
        const t = i / 255;
        const k = Math.max(1, stops.findIndex((s) => s[0] >= t));
        const a = stops[k - 1];
        const b = stops[k];
        const f = (t - a[0]) / (b[0] - a[0]);
        for (let c = 0; c < 3; c++) lut[i * 4 + c] = Math.round(a[c + 1] + f * (b[c + 1] - a[c + 1]));
        lut[i * 4 + 3] = 255;
      }
      return lut;
    }
    case 'grayscale':
      return lutGrayscale();
    case 'jet':
      return lutJet();
    default:
      return lutTurbo();
  }
}

/** Map one dB value to a LUT index under the given display range. */
export function mapDbToLutIndex(db: number, minDb: number, range: number): number {
  const t = (db - minDb) / range;
  return Math.max(0, Math.min(255, Math.round(t * 255)));
}

/** Blend a new frame row into the float history at ``outOff``.
 *  ``prevRow`` (the previously-newest row, now shifted to row 1) is
 *  blended at (1−alpha) for temporal smoothing (slice-132: raw
 *  per-bin noise speckle averages down; steady carriers persist). */
export function blendRow(
  out: Float32Array,
  outOff: number,
  bins: ArrayLike<number>,
  prevRow: Float32Array | null,
  alpha: number,
): void {
  for (let i = 0; i < bins.length; i++) {
    out[outOff + i] = prevRow
      ? prevRow[i] <= -190
        ? bins[i]
        : alpha * bins[i] + (1 - alpha) * prevRow[i]
      : bins[i];
  }
}

export class WaterfallRenderer {
  private gl: WebGL2RenderingContext;
  private cfg: WaterfallRendererConfig;
  private rafId: number | null = null;
  private pendingFrame: FFTFrame | null = null;
  private resizeObserver: ResizeObserver | null = null;
  /** Crosshair/tuned-marker overlays (slice-4.6). */
  private overlay!: OverlayRenderer;
  private overlays: VizOverlays = EMPTY_OVERLAYS;
  private axis: FreqAxis | null = null;
  /** The canvas we render into (HTMLCanvasElement on main thread,
   *  OffscreenCanvas when running in a worker via slice-11). */
  private canvasEl: HTMLCanvasElement | OffscreenCanvas;

  // GL resources
  private program: WebGLProgram | null = null;
  private vao: WebGLVertexArrayObject | null = null;
  private historyTexture: WebGLTexture | null = null;
  private lutTexture: WebGLTexture | null = null;
  private uHistoryLoc: WebGLUniformLocation | null = null;
  private uLutLoc: WebGLUniformLocation | null = null;
  private uFillLoc: WebGLUniformLocation | null = null;
  private uViewLoc: WebGLUniformLocation | null = null;
  /** Slice-138: visible sub-window of the span (fractions). */
  private view: ViewWindow = { ...FULL_VIEW };
  /** Rows actually written since buffer (re)creation (slice-131). */
  private rowsWritten = 0;
  private ranger: AutoRanger | null = null;

  // CPU-side history (slice-132): raw dB floats (historyRows × binCount)
  // + RGBA8 staging buffer mapped through the CURRENT display range
  // on upload — range changes re-map retroactively (no baked seam).
  private historyFloat: Float32Array;
  private uploadBuffer: Uint8Array;
  private lastRemapRange: { minDb: number; maxDb: number } | null = null;
  private binCount: number = 0;
  /** Frequency axis the stored history rows are aligned to. */
  private historyAxis: FreqAxis | null = null;

  /** The backing canvas element (HTMLCanvasElement on main thread,
   *  OffscreenCanvas when running in a worker via slice-11). */
  get canvas(): HTMLCanvasElement | OffscreenCanvas {
    return this.canvasEl;
  }

  constructor(canvas: HTMLCanvasElement | OffscreenCanvas, cfg: WaterfallRendererConfig) {
    const gl = (canvas as HTMLCanvasElement).getContext('webgl2', {
      antialias: false,
      premultipliedAlpha: false,
      preserveDrawingBuffer: false,
    }) as WebGL2RenderingContext | null;
    if (!gl) throw new Error('WebGL2 not supported in this browser');
    this.gl = gl;
    this.canvasEl = canvas;
    this.cfg = cfg;

    this.historyFloat = new Float32Array(cfg.historyRows * 4); // initial 0×0; resized on first frame
    this.uploadBuffer = new Uint8Array(cfg.historyRows * 4);

    this.initGL();
    this.resize();
    // ResizeObserver is only available on the main thread; in a worker
    // (OffscreenCanvas), the host must post explicit 'resize' messages.
    if (typeof ResizeObserver !== 'undefined') {
      this.resizeObserver = new ResizeObserver(() => this.resize());
      this.resizeObserver.observe(canvas as HTMLCanvasElement);
    }

    console.info('[WaterfallRenderer] initialized', { cfg, worker: typeof window === 'undefined' });
  }

  /** Visible frequency axis (full span narrowed by the view window;
   *  null before the first frame). Crosshair math uses this so pixel
   *  fractions map through the zoom (slice-138). */
  getAxis(): FreqAxis | null {
    return this.axis ? visibleAxis(this.axis, this.view) : null;
  }

  /** Slice-138: set the visible sub-window and redraw. */
  setViewWindow(v: ViewWindow): void {
    this.view = { lo: v.lo, hi: v.hi };
    this.render();
  }

  /** Update crosshair/tuned overlays; redraws on the next RAF (no upload). */
  setOverlays(ov: VizOverlays): void {
    this.overlays = ov;
    this.schedule();
  }

  private initGL(): void {
    const gl = this.gl;

    // Compile shaders.
    const vs = this.compile(gl.VERTEX_SHADER, VERT_SRC);
    const fs = this.compile(gl.FRAGMENT_SHADER, FRAG_SRC);
    const prog = gl.createProgram();
    if (!prog) throw new Error('failed to create program');
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      const log = gl.getProgramInfoLog(prog);
      gl.deleteProgram(prog);
      throw new Error('program link failed: ' + log);
    }
    this.program = prog;

    // Fullscreen triangle (covers viewport with a single triangle; clip-space).
    const verts = new Float32Array([-1, -1, 3, -1, -1, 3]);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, verts, gl.STATIC_DRAW);

    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    // Attribute location 0 is hardcoded via layout(location=0) in the shader.
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    this.vao = vao;

    // LUT texture: 256×1 RGBA8.
    this.lutTexture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, this.lutTexture);
    const lut = colormapLut(this.cfg.colorMap);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 256, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, lut);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);

    // Uniforms.
    this.uHistoryLoc = gl.getUniformLocation(this.program, 'u_history');
    this.uLutLoc = gl.getUniformLocation(this.program, 'u_lut');
    this.uFillLoc = gl.getUniformLocation(this.program, 'u_fill');
    this.uViewLoc = gl.getUniformLocation(this.program, 'u_view');

    // Overlay pass (own program + VAO; slice-4.6 crosshair/tuned markers).
    this.overlay = new OverlayRenderer(gl);
  }

  private compile(type: number, src: string): WebGLShader {
    const gl = this.gl;
    const sh = gl.createShader(type);
    if (!sh) throw new Error('failed to create shader');
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      const log = gl.getShaderInfoLog(sh);
      gl.deleteShader(sh);
      throw new Error('shader compile failed: ' + log);
    }
    return sh;
  }

  resize(): void {
    // The canvas is either an HTMLCanvasElement (main thread) or an
    // OffscreenCanvas (worker). On main thread we read clientWidth +
    // devicePixelRatio; in the worker we use the existing width/height
    // (the host posts explicit resize messages when its OffscreenCanvas
    // backing needs to change).
    const dpr = (typeof window !== 'undefined' ? window.devicePixelRatio : 1) || 1;
    const clientW = (this.canvasEl as HTMLCanvasElement).clientWidth ?? this.canvasEl.width;
    const clientH = (this.canvasEl as HTMLCanvasElement).clientHeight ?? this.canvasEl.height;
    const w = Math.max(1, Math.floor(clientW * dpr));
    const h = Math.max(1, Math.floor(clientH * dpr));
    if (this.canvasEl.width !== w || this.canvasEl.height !== h) {
      this.canvasEl.width = w;
      this.canvasEl.height = h;
    }
    this.gl.viewport(0, 0, w, h);
  }

  pushFrame(frame: FFTFrame): void {
    this.pendingFrame = frame;
    this.schedule();
  }

  /** Synchronous render (slice-127: the render-worker path calls this
   *  directly — worker RAF can be throttled for offscreen canvases,
   *  which starved waterfall history updates). */
  renderNow(): void {
    this.render();
  }

  /** (Re)allocate float history + upload buffers + texture for a bin count. */
  private ensureBuffer(binCount: number): void {
    if (this.binCount === binCount) return;
    const gl = this.gl;
    this.binCount = binCount;
    this.historyFloat = new Float32Array(this.cfg.historyRows * binCount);
    // Slice-132: pre-fill float history far below any display floor
    // so unwritten rows map to LUT index 0 (dark) under any range.
    this.historyFloat.fill(-120);
    this.uploadBuffer = new Uint8Array(this.cfg.historyRows * binCount * 4);
    this.lastRemapRange = null;
    this.rowsWritten = 0;
    this.historyAxis = null;
    if (this.historyTexture) gl.deleteTexture(this.historyTexture);
    this.historyTexture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, this.historyTexture);
    gl.texImage2D(
      gl.TEXTURE_2D,
      0,
      gl.RGBA,
      binCount,
      this.cfg.historyRows,
      0,
      gl.RGBA,
      gl.UNSIGNED_BYTE,
      this.uploadBuffer,
    );
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  }

  /** Track the frame axis history belongs to.
   *
   *  Slice-146 (revises slice-144): centre-frequency changes do NOT
   *  shift stored rows. Shifting carved EMPTY wedges into the
   *  history on every click-tune ("washes the data away" — user
   *  report), and edge-fill smeared ribbons instead. Reference
   *  clients (Kiwi/OpenWebRX) simply keep scrolling: old rows stay
   *  where they were written, new rows land at the new centre.
   *  A sample-rate change still clears (the row scale itself
   *  changed) and resets the written count so the u_fill stretch
   *  regrows the picture instead of scrolling EMPTY rows off. */
  private alignHistory(centerHz: number, sampleRateHz: number): void {
    const prev = this.historyAxis;
    if (!prev || prev.sampleRateHz !== sampleRateHz) {
      if (prev) {
        this.historyFloat.fill(EMPTY_DB);
        this.rowsWritten = 0;
        this.lastRemapRange = null;
      }
    }
    this.historyAxis = { centerHz, sampleRateHz };
  }

  /** Shift history down 1 row and blend-write the new frame as row 0. */
  private pushRowFloats(bins: ArrayLike<number>): void {
    const rowFloats = this.binCount;
    this.historyFloat.copyWithin(
      rowFloats,
      0,
      (this.cfg.historyRows - 1) * rowFloats,
    );
    const prevRow =
      this.rowsWritten > 0
        ? this.historyFloat.subarray(rowFloats, rowFloats * 2)
        : null;
    // Slice-147: stronger temporal smoothing (0.45) — reference
    // clients average FFT frames; raw single-frame noise grain
    // was the main texture difference vs TRXdeck.
    blendRow(this.historyFloat, 0, bins, prevRow, 0.45);
    this.rowsWritten = Math.min(this.cfg.historyRows, this.rowsWritten + 1);
  }

  /** Map float history → upload buffer under `dispRange` and upload.
   *  Full remap only when the range drifted >0.35 dB since the last
   *  remap (retroactive — no baked seam); otherwise map row 0 only. */
  private remapAndUpload(dispRange: { minDb: number; maxDb: number }): void {
    const gl = this.gl;
    const needsRemap =
      this.lastRemapRange === null ||
      Math.abs(dispRange.minDb - this.lastRemapRange.minDb) > 0.35 ||
      Math.abs(dispRange.maxDb - this.lastRemapRange.maxDb) > 0.35;
    const count = needsRemap ? this.cfg.historyRows * this.binCount : this.binCount;
    // Slice-143 (external review): on the row-0-only path the float
    // history already scrolled (pushRowFloats) but the upload buffer
    // had not — rows 1+ stayed frozen until the next full remap
    // (masked by frequent ranger drift). Scroll the upload buffer
    // too, and colour the new row with the SAME range the older
    // rows were mapped with (lastRemapRange), so the seam-free
    // single-range invariant holds between remaps.
    const mapRange = needsRemap ? dispRange : this.lastRemapRange!;
    if (!needsRemap) {
      const rowBytes = this.binCount * 4;
      this.uploadBuffer.copyWithin(rowBytes, 0, (this.cfg.historyRows - 1) * rowBytes);
    }
    const range = mapRange.maxDb - mapRange.minDb;
    for (let i = 0; i < count; i++) {
      const v = mapDbToLutIndex(this.historyFloat[i], mapRange.minDb, range);
      const o = i * 4;
      this.uploadBuffer[o] = v;
      this.uploadBuffer[o + 1] = v;
      this.uploadBuffer[o + 2] = v;
      this.uploadBuffer[o + 3] = 255;
    }
    if (needsRemap) {
      this.lastRemapRange = { minDb: dispRange.minDb, maxDb: dispRange.maxDb };
    }
    gl.bindTexture(gl.TEXTURE_2D, this.historyTexture);
    gl.texSubImage2D(
      gl.TEXTURE_2D,
      0,
      0,
      0,
      this.binCount,
      this.cfg.historyRows,
      gl.RGBA,
      gl.UNSIGNED_BYTE,
      this.uploadBuffer,
    );
  }

  /** Hydrate history from a session frame ring (slice-135).
   *  Frames are oldest→newest raw dB bins. No-op if live frames have
   *  already arrived (live wins). */
  hydrate(frames: HistoryRow[]): void {
    if (frames.length === 0 || this.rowsWritten > 0) return;
    for (const f of frames) {
      this.ensureBuffer(f.bins.length);
      this.alignHistory(f.centerFreq, f.sampleRate);
      this.pushRowFloats(f.bins);
    }
    const last = frames[frames.length - 1].bins;
    const dispRange = this.cfg.autoRange
      ? (this.ranger ??= new AutoRanger(this.cfg.minDb, this.cfg.maxDb)).update(last)
      : this.cfg;
    this.lastRemapRange = null; // force full remap under current range
    this.remapAndUpload(dispRange);
    this.render();
  }

  /** Schedule one RAF pass (deduped — fast mousemoves coalesce). */
  private schedule(): void {
    if (this.rafId == null) {
      this.rafId = requestAnimationFrame(() => this.render());
    }
  }

  private render(): void {
    this.rafId = null;
    const frame = this.pendingFrame;
    this.pendingFrame = null;

    const gl = this.gl;

    if (frame) {
      this.axis = { centerHz: frame.centerFreq, sampleRateHz: frame.sampleRate };

      // Resize history buffers if binCount changed (e.g., on first frame).
      this.ensureBuffer(frame.bins.length);

      const bins = frame.bins;
      const dispRange = this.cfg.autoRange
        ? (this.ranger ??= new AutoRanger(this.cfg.minDb, this.cfg.maxDb)).update(bins)
        : this.cfg;
      const range = dispRange.maxDb - dispRange.minDb;

      void range;
      this.alignHistory(frame.centerFreq, frame.sampleRate);
      this.pushRowFloats(bins);
      this.remapAndUpload(dispRange);
    } else if (!this.historyTexture) {
      // Overlay-only redraw before any frame arrived — nothing to draw under.
      return;
    }

    // Draw the fullscreen triangle.
    gl.clearColor(0.027, 0.035, 0.051, 1.0);
    gl.clear(gl.COLOR_BUFFER_BIT);

    gl.useProgram(this.program);
    gl.bindVertexArray(this.vao);

    // Bind history texture to unit 0.
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, this.historyTexture);
    gl.uniform1i(this.uHistoryLoc, 0);

    // Bind LUT texture to unit 1.
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, this.lutTexture);
    gl.uniform1i(this.uLutLoc, 1);
    gl.uniform1f(
      this.uFillLoc,
      Math.min(1, this.rowsWritten / Math.max(1, this.cfg.historyRows)),
    );
    gl.uniform2f(this.uViewLoc, this.view.lo, this.view.hi);


    gl.drawArrays(gl.TRIANGLES, 0, 3);

    // Crosshair / tuned-marker overlays (slice-4.6) — visible axis
    // so markers track the zoom window (slice-138). Slice-157: the
    // passband rectangle now draws here too (translucent, draggable
    // aperture) — alpha is low enough to keep the waterfall readable.
    if (this.axis) {
      this.overlay.draw(
        { ...this.overlays, showPassbandRect: true },
        visibleAxis(this.axis, this.view),
      );
    }
  }

  dispose(): void {
    if (this.rafId != null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    this.resizeObserver?.disconnect();
    this.resizeObserver = null;
    this.overlay.dispose();
    const gl = this.gl;
    if (this.historyTexture) gl.deleteTexture(this.historyTexture);
    if (this.lutTexture) gl.deleteTexture(this.lutTexture);
    if (this.vao) gl.deleteVertexArray(this.vao);
    if (this.program) gl.deleteProgram(this.program);
  }
}
