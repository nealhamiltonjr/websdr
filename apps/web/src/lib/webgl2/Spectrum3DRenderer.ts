/** 3D RF spectrum scope: live trace at the front, history receding.
 *
 *  History lives in an R8 texture used as a ring, so each frame uploads one
 *  row. Rows are drawn back to front as opaque curtains, which hides what is
 *  behind them without a depth buffer. */

import { VIEW, prepareRow } from './spectrum3dMath';
import { shiftColumns } from './spectrum3dShift';

export const COLS = 1024;
export const ROWS = 96;

const VERT = `#version 300 es
precision highp float;
uniform highp sampler2D u_hist;
uniform int u_row;      // texture row to draw
uniform float u_depth;  // 0 front .. 1 back
uniform int u_line;     // 0 = curtain, 1 = crest
uniform float u_trans;  // depth where the surface transitions (styles 1/2)
uniform int u_style;    // 0 classic curtains, 1 same-plane tail, 2 fall-through
out float v_level;
out float v_top;
out float v_flat;
void main() {
  int col = u_line == 1 ? gl_VertexID : gl_VertexID / 2;
  float top = u_line == 1 ? 1.0 : float(gl_VertexID & 1);
  float level = texelFetch(u_hist, ivec2(col, u_row), 0).r;
  float frac = float(col) / float(${COLS - 1});
  float shrinkF = 1.0 - ${VIEW.back} * u_depth;
  float yBase = ${VIEW.base.toFixed(2)} + ${VIEW.rise.toFixed(2)} * u_depth;
  float heightScale = 1.0 - ${VIEW.shrink} * u_depth;
  float flatMix = 0.0;
  float lvlE = level;
  if (u_style == 1) {
    // Slice-160 same-plane tail: beyond u_trans the surface lies
    // flat and shades like waterfall pixels, continuing behind.
    flatMix = smoothstep(u_trans - 0.08, u_trans + 0.18, u_depth);
  } else if (u_style == 3) {
    // Slice-165 cascade (cloned tail flow, front→back): depth-
    // compensated emphasis so strong signals stay strong to the
    // back edge; beyond u_trans rows FALL UP into a standing
    // spectrum wall (final-strength profile, stacked strips).
    if (u_depth < u_trans) {
      float sd = u_depth / u_trans;
      yBase = ${VIEW.base.toFixed(2)} + ${VIEW.rise.toFixed(2)} * sd;
      shrinkF = 1.0 - ${VIEW.back} * sd;
      lvlE = clamp(level * (1.0 + 1.2 * sd), 0.0, 1.0);
      flatMix = 0.0;
    } else {
      float fu = (u_depth - u_trans) / (1.0 - u_trans);
      yBase = (${VIEW.base.toFixed(2)} + ${VIEW.rise.toFixed(2)}) + fu * 0.55;
      shrinkF = 1.0 - ${VIEW.back} * u_depth;
      lvlE = clamp(level * 2.2, 0.0, 1.0);
      flatMix = 1.0;
    }
  } else if (u_style == 2) {
    // Slice-164 fall-through corrected (sdroxide flow): ONE continuous
    // age stream — newest rows are born at the BACK (top, narrow),
    // flow FORWARD to the front edge, then FALL through the seam
    // into the waterfall below (newest at the seam, aging downward).
    // depth < u_trans: 3D scope zone (back → front).
    // depth >= u_trans: waterfall zone (seam → bottom).
    if (u_depth < u_trans) {
      float sd = u_depth / u_trans; // 0 back/newest .. 1 front/seam
      shrinkF = (1.0 - ${VIEW.back}) + ${VIEW.back} * sd;
      yBase = mix(${(VIEW.base + VIEW.rise).toFixed(2)}, -0.30, sd);
      heightScale = 0.6 + 0.4 * sd; // peaks grow as they approach
      flatMix = 0.0;
    } else {
      float wf = (u_depth - u_trans) / (1.0 - u_trans);
      yBase = -0.30 - wf * 0.70;
      shrinkF = 1.0;
      flatMix = 1.0;
    }
  }
  float x = (frac * 2.0 - 1.0) * shrinkF * ${VIEW.side};
  float y = yBase
          + lvlE * top * ${VIEW.height} * heightScale * (1.0 - flatMix);
  // Flat/fallen rows are degenerate lines otherwise — extend the
  // top verts one row-step so each row tiles as a filled strip:
  // DOWN for tail/fall zones, UP for the cascade fall-up wall.
  float ext = (u_style == 3) ? 0.021 : -0.024;
  y += top * ext * flatMix * step(0.5, float(u_style));
  v_level = lvlE;
  v_top = top;
  v_flat = flatMix;
  gl_Position = vec4(x, y, 0.0, 1.0);
}`;

const FRAG = `#version 300 es
precision highp float;
precision highp int;
uniform float u_depth;
uniform int u_line;
in float v_level;
in float v_top;
in float v_flat;
out vec4 color;
vec3 ramp(float t) {
  vec3 c = mix(vec3(0.05, 0.16, 0.38), vec3(0.0, 0.66, 0.78), smoothstep(0.05, 0.4, t));
  c = mix(c, vec3(0.98, 0.86, 0.25), smoothstep(0.4, 0.75, t));
  return mix(c, vec3(1.0, 0.98, 0.92), smoothstep(0.8, 1.0, t));
}
void main() {
  float fade = 1.0 - 0.6 * u_depth;
  vec3 floorColor = vec3(0.012, 0.022, 0.05);
  vec3 curtain = u_line == 1
    ? ramp(v_level) * fade
    : mix(floorColor, ramp(v_level) * 0.55 * fade, v_top * smoothstep(0.02, 0.5, v_level));
  // Flat/fallen zone shades as full-brightness waterfall pixels.
  vec3 flatCol = ramp(v_level);
  vec3 c = mix(curtain, flatCol, v_flat);
  color = vec4(c, 1.0);
}`;

/** Scope look (slice-162): 'fall' = sdroxide fall-through waterfall,
 *  'tail' = slice-160 same-plane flattening, 'classic' = pre-160
 *  full-depth curtains. */
export type Spectrum3DStyle = 'fall' | 'tail' | 'classic' | 'cascade';

const STYLE_PRESETS: Record<
  Spectrum3DStyle,
  { code: number; spanDb: number; floorOffsetDb: number; transDepth: number }
> = {
  fall: { code: 2, spanDb: 30, floorOffsetDb: 1.5, transDepth: 0.4 },
  cascade: { code: 3, spanDb: 30, floorOffsetDb: 1.5, transDepth: 0.72 },
  tail: { code: 1, spanDb: 30, floorOffsetDb: 1.5, transDepth: 0.62 },
  classic: { code: 0, spanDb: 45, floorOffsetDb: 3.0, transDepth: 0.62 },
};

export class Spectrum3DRenderer {
  private gl: WebGL2RenderingContext;
  private program: WebGLProgram;
  private texture: WebGLTexture;
  private history = new Uint8Array(COLS * ROWS);
  private head = 0;
  private filled = 0;
  private axis: { centerHz: number; sampleRateHz: number } | null = null;
  private pending = 0;

  /** dB from the noise floor to the top of the scale. */
  spanDb = 30;
  /** Depth where styles tail/fall transition to the waterfall. */
  transDepth = 0.62;
  /** Active look (slice-162). */
  style: Spectrum3DStyle = 'fall';
  private styleCode = 2;
  private floorOffsetDb = 1.5;

  /** Apply a style preset (geometry code + contrast parameters).
   *  Wheel gain adjustments to spanDb afterwards still work. */
  setStyle(style: Spectrum3DStyle): void {
    const p = STYLE_PRESETS[style];
    this.style = style;
    this.styleCode = p.code;
    this.spanDb = p.spanDb;
    this.floorOffsetDb = p.floorOffsetDb;
    this.transDepth = p.transDepth;
    this.schedule();
  }

  constructor(private canvas: HTMLCanvasElement) {
    const gl = canvas.getContext('webgl2', { antialias: true });
    if (!gl) throw new Error('WebGL2 not supported in this browser');
    this.gl = gl;
    const program = gl.createProgram()!;
    for (const [type, src] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, FRAG]] as const) {
      const shader = gl.createShader(type)!;
      gl.shaderSource(shader, src);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
        throw new Error('[Spectrum3D] ' + gl.getShaderInfoLog(shader));
      }
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      throw new Error('[Spectrum3D] ' + gl.getProgramInfoLog(program));
    }
    this.program = program;
    this.texture = gl.createTexture()!;
    gl.bindTexture(gl.TEXTURE_2D, this.texture);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, COLS, ROWS, 0, gl.RED, gl.UNSIGNED_BYTE, this.history);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  }

  push(bins: ArrayLike<number>, centerHz: number, sampleRateHz: number): void {
    const gl = this.gl;
    gl.bindTexture(gl.TEXTURE_2D, this.texture);
    if (this.realign(centerHz, sampleRateHz)) {
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, COLS, ROWS, gl.RED, gl.UNSIGNED_BYTE, this.history);
    }
    this.head = (this.head + 1) % ROWS;
    this.filled = Math.min(ROWS, this.filled + 1);
    const row = prepareRow(bins, COLS, this.spanDb, this.floorOffsetDb);
    this.history.set(row, this.head * COLS);
    gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, this.head, COLS, 1, gl.RED, gl.UNSIGNED_BYTE, row);
    this.schedule();
  }

  /** Keep old rows at their true frequency; returns true if they moved. */
  private realign(centerHz: number, sampleRateHz: number): boolean {
    const prev = this.axis;
    if (!prev || prev.sampleRateHz !== sampleRateHz) {
      this.axis = { centerHz, sampleRateHz };
      this.history.fill(0);
      this.filled = 0;
      return prev !== null;
    }
    const colHz = sampleRateHz / COLS;
    const dx = Math.round((prev.centerHz - centerHz) / colHz);
    if (dx === 0) return false;
    shiftColumns(this.history, COLS, dx);
    this.axis = { centerHz: prev.centerHz - dx * colHz, sampleRateHz };
    return true;
  }

  schedule(): void {
    if (this.pending) return;
    this.pending = requestAnimationFrame(() => {
      this.pending = 0;
      this.render();
    });
  }

  render(): void {
    const gl = this.gl;
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.floor(this.canvas.clientWidth * dpr));
    const h = Math.max(1, Math.floor(this.canvas.clientHeight * dpr));
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    gl.viewport(0, 0, w, h);
    gl.clearColor(0.008, 0.012, 0.028, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.useProgram(this.program);
    gl.bindTexture(gl.TEXTURE_2D, this.texture);
    const loc = (name: string) => gl.getUniformLocation(this.program, name);
    const uRow = loc('u_row');
    const uDepth = loc('u_depth');
    const uLine = loc('u_line');
    const uTrans = loc('u_trans');
    gl.uniform1f(uTrans, this.transDepth);
    gl.uniform1i(loc('u_style'), this.styleCode);
    for (let age = this.filled - 1; age >= 0; age--) {
      gl.uniform1i(uRow, (this.head - age + ROWS) % ROWS);
      gl.uniform1f(uDepth, age / (ROWS - 1));
      gl.uniform1i(uLine, 0);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, COLS * 2);
      gl.uniform1i(uLine, 1);
      gl.drawArrays(gl.LINE_STRIP, 0, COLS);
    }
  }

  dispose(): void {
    cancelAnimationFrame(this.pending);
    this.gl.deleteTexture(this.texture);
    this.gl.deleteProgram(this.program);
  }
}
