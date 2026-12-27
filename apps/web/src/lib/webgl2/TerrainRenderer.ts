/** TerrainRenderer — 3D audio-spectrum surface (slice-133).
 *
 *  WebGL2 mesh: x = frequency, z = time (newest at front +z),
 *  y = level height (normalized 0..1, also drives the colormap
 *  lookup). Orbit camera (yaw/pitch/distance) via rotate()/zoom().
 *  Geometry building is a pure exported helper (unit-tested);
 *  rendering mirrors WaterfallRenderer's GL boilerplate patterns.
 */

import { colormapLut } from './WaterfallRenderer';

export interface TerrainGeometry {
  positions: Float32Array;
  normals: Float32Array;
  heights: Float32Array;
}

/** Build grid positions/normals/heights from a rows×cols dB grid.
 *  Row 0 is the OLDEST spectrum (far edge, z=−1); last row newest (z=+1). */
export function buildTerrainGeometry(
  data: ArrayLike<number>,
  cols: number,
  rows: number,
  minDb: number,
  maxDb: number,
  heightScale = 0.6,
): TerrainGeometry {
  const positions = new Float32Array(cols * rows * 3);
  const normals = new Float32Array(cols * rows * 3);
  const heights = new Float32Array(cols * rows);
  const range = Math.max(maxDb - minDb, 1e-6);
  const hAt = (r: number, c: number): number => {
    const t = (data[r * cols + c] - minDb) / range;
    return Math.max(0, Math.min(1, t));
  };
  const dx = cols > 1 ? 2 / (cols - 1) : 2;
  const dz = rows > 1 ? 2 / (rows - 1) : 2;
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const i = r * cols + c;
      const h = hAt(r, c);
      heights[i] = h;
      positions[i * 3] = cols > 1 ? -1 + (2 * c) / (cols - 1) : 0;
      positions[i * 3 + 1] = h * heightScale;
      positions[i * 3 + 2] = rows > 1 ? -1 + (2 * r) / (rows - 1) : 0;
      const cL = Math.max(0, c - 1);
      const cR = Math.min(cols - 1, c + 1);
      const rU = Math.max(0, r - 1);
      const rD = Math.min(rows - 1, r + 1);
      const dhdx = ((hAt(r, cR) - hAt(r, cL)) * heightScale) / ((cR - cL || 1) * dx);
      const dhdz = ((hAt(rD, c) - hAt(rU, c)) * heightScale) / ((rD - rU || 1) * dz);
      let nx = -dhdx;
      let nz = -dhdz;
      let ny = 1;
      const len = Math.hypot(nx, ny, nz) || 1;
      nx /= len;
      ny /= len;
      nz /= len;
      normals[i * 3] = nx;
      normals[i * 3 + 1] = ny;
      normals[i * 3 + 2] = nz;
    }
  }
  return { positions, normals, heights };
}

function mat4Perspective(fovy: number, aspect: number, near: number, far: number): Float32Array {
  const f = 1 / Math.tan(fovy / 2);
  const out = new Float32Array(16);
  out[0] = f / aspect;
  out[5] = f;
  out[10] = (far + near) / (near - far);
  out[11] = -1;
  out[14] = (2 * far * near) / (near - far);
  return out;
}

function mat4LookAt(
  eye: readonly [number, number, number],
  center: readonly [number, number, number],
  up: readonly [number, number, number],
): Float32Array {
  const z = norm3(sub3(eye, center));
  const x = norm3(cross3(up, z));
  const y = cross3(z, x);
  const out = new Float32Array(16);
  out[0] = x[0]; out[4] = x[1]; out[8] = x[2];
  out[1] = y[0]; out[5] = y[1]; out[9] = y[2];
  out[2] = z[0]; out[6] = z[1]; out[10] = z[2];
  out[12] = -dot3(x, eye);
  out[13] = -dot3(y, eye);
  out[14] = -dot3(z, eye);
  out[15] = 1;
  return out;
}

function sub3(a: readonly number[], b: readonly number[]): [number, number, number] {
  return [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
}
function cross3(a: readonly number[], b: readonly number[]): [number, number, number] {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}
function dot3(a: readonly number[], b: readonly number[]): number {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}
function norm3(a: readonly number[]): [number, number, number] {
  const l = Math.hypot(a[0], a[1], a[2]) || 1;
  return [a[0] / l, a[1] / l, a[2] / l];
}

function mat4Multiply(a: Float32Array, b: Float32Array): Float32Array {
  const out = new Float32Array(16);
  for (let c = 0; c < 4; c++) {
    for (let r = 0; r < 4; r++) {
      let s = 0;
      for (let k = 0; k < 4; k++) s += a[k * 4 + r] * b[c * 4 + k];
      out[c * 4 + r] = s;
    }
  }
  return out;
}

const VERT_SRC = `#version 300 es
layout(location = 0) in vec3 a_pos;
layout(location = 1) in vec3 a_norm;
layout(location = 2) in float a_h;
uniform mat4 u_mvp;
uniform mat3 u_normMat;
out float v_h;
out float v_shade;
void main() {
  v_h = a_h;
  vec3 n = normalize(u_normMat * a_norm);
  vec3 lightDir = normalize(vec3(0.45, 0.8, 0.55));
  v_shade = 0.45 + 0.55 * max(dot(n, lightDir), 0.0);
  gl_Position = u_mvp * vec4(a_pos, 1.0);
}
`;

const FRAG_SRC = `#version 300 es
precision highp float;
uniform sampler2D u_lut;
in float v_h;
in float v_shade;
out vec4 outColor;
void main() {
  vec3 c = texture(u_lut, vec2(clamp(v_h, 0.0, 1.0), 0.5)).rgb;
  outColor = vec4(c * v_shade, 1.0);
}
`;

export interface TerrainRendererConfig {
  colorMap: 'radio' | 'viridis' | 'turbo' | 'grayscale' | 'jet';
}

export class TerrainRenderer {
  private gl: WebGL2RenderingContext;
  private cfg: TerrainRendererConfig;
  private canvasEl: HTMLCanvasElement | OffscreenCanvas;
  private program: WebGLProgram | null = null;
  private vao: WebGLVertexArrayObject | null = null;
  private posBuf: WebGLBuffer | null = null;
  private normBuf: WebGLBuffer | null = null;
  private hBuf: WebGLBuffer | null = null;
  private idxBuf: WebGLBuffer | null = null;
  private lutTexture: WebGLTexture | null = null;
  private uMvpLoc: WebGLUniformLocation | null = null;
  private uNormLoc: WebGLUniformLocation | null = null;
  private uLutLoc: WebGLUniformLocation | null = null;
  private resizeObserver: ResizeObserver | null = null;
  private indexCount = 0;
  private yaw = -0.5;
  private pitch = 0.62;
  private dist = 2.0;

  constructor(canvas: HTMLCanvasElement | OffscreenCanvas, cfg: TerrainRendererConfig) {
    const gl = (canvas as HTMLCanvasElement).getContext('webgl2', {
      antialias: true,
      premultipliedAlpha: false,
      preserveDrawingBuffer: false,
    }) as WebGL2RenderingContext | null;
    if (!gl) throw new Error('WebGL2 not supported in this browser');
    this.gl = gl;
    this.canvasEl = canvas;
    this.cfg = cfg;
    this.initGl();
    if (typeof ResizeObserver !== 'undefined') {
      this.resizeObserver = new ResizeObserver(() => this.resize());
      this.resizeObserver.observe(canvas as Element);
    }
  }

  private initGl(): void {
    const gl = this.gl;
    const compile = (type: number, src: string): WebGLShader => {
      const sh = gl.createShader(type);
      if (!sh) throw new Error('[TerrainRenderer] failed to create shader');
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        const log = gl.getShaderInfoLog(sh);
        gl.deleteShader(sh);
        throw new Error('[TerrainRenderer] compile failed: ' + log);
      }
      return sh;
    };
    const prog = gl.createProgram();
    if (!prog) throw new Error('[TerrainRenderer] failed to create program');
    gl.attachShader(prog, compile(gl.VERTEX_SHADER, VERT_SRC));
    gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, FRAG_SRC));
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      const log = gl.getProgramInfoLog(prog);
      gl.deleteProgram(prog);
      throw new Error('[TerrainRenderer] link failed: ' + log);
    }
    this.program = prog;
    this.uMvpLoc = gl.getUniformLocation(prog, 'u_mvp');
    this.uNormLoc = gl.getUniformLocation(prog, 'u_normMat');
    this.uLutLoc = gl.getUniformLocation(prog, 'u_lut');

    this.vao = gl.createVertexArray();
    gl.bindVertexArray(this.vao);
    this.posBuf = gl.createBuffer();
    this.normBuf = gl.createBuffer();
    this.hBuf = gl.createBuffer();
    this.idxBuf = gl.createBuffer();

    const lut = colormapLut(this.cfg.colorMap);
    this.lutTexture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, this.lutTexture);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 256, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, lut);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  }

  private resize(): void {
    const gl = this.gl;
    const canvas = this.canvasEl as HTMLCanvasElement & OffscreenCanvas;
    const dpr = (typeof window !== 'undefined' ? window.devicePixelRatio : 1) || 1;
    const w = Math.max(1, Math.floor((canvas.clientWidth || canvas.width || 300) * dpr));
    const h = Math.max(1, Math.floor((canvas.clientHeight || canvas.height || 150) * dpr));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    gl.viewport(0, 0, w, h);
    this.render();
  }

  /** Orbit the camera (radians). */
  rotate(dyaw: number, dpitch: number): void {
    this.yaw += dyaw;
    this.pitch = Math.max(0.15, Math.min(1.45, this.pitch + dpitch));
    this.render();
  }

  /** Zoom by factor (>1 = closer). */
  zoom(factor: number): void {
    this.dist = Math.max(1.1, Math.min(9, this.dist / factor));
    this.render();
  }

  /** Upload a new surface grid (rows × cols dB values) and draw it. */
  setSurface(data: ArrayLike<number>, cols: number, rows: number, minDb: number, maxDb: number): void {
    const gl = this.gl;
    if (!this.program || rows < 2 || cols < 2) return;
    const geom = buildTerrainGeometry(data, cols, rows, minDb, maxDb);
    gl.bindVertexArray(this.vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.posBuf);
    gl.bufferData(gl.ARRAY_BUFFER, geom.positions, gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.normBuf);
    gl.bufferData(gl.ARRAY_BUFFER, geom.normals, gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.hBuf);
    gl.bufferData(gl.ARRAY_BUFFER, geom.heights, gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.posBuf);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.normBuf);
    gl.enableVertexAttribArray(1);
    gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.hBuf);
    gl.enableVertexAttribArray(2);
    gl.vertexAttribPointer(2, 1, gl.FLOAT, false, 0, 0);
    // Indices (rebuilt when dims change; bufferData each upload is cheap at these sizes).
    const idx = new Uint32Array((cols - 1) * (rows - 1) * 6);
    let k = 0;
    for (let r = 0; r < rows - 1; r++) {
      for (let c = 0; c < cols - 1; c++) {
        const a = r * cols + c;
        const b = a + 1;
        const d = a + cols;
        const e = d + 1;
        idx[k++] = a; idx[k++] = d; idx[k++] = b;
        idx[k++] = b; idx[k++] = d; idx[k++] = e;
      }
    }
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, this.idxBuf);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, idx, gl.DYNAMIC_DRAW);
    this.indexCount = idx.length;
    this.render();
  }

  render(): void {
    const gl = this.gl;
    if (!this.program || !this.vao || this.indexCount === 0) return;
    const canvas = this.canvasEl as HTMLCanvasElement & OffscreenCanvas;
    const aspect = Math.max(1, canvas.width) / Math.max(1, canvas.height);
    // Wide-short panels: pull the camera in so the surface fills the
    // frame instead of floating small in a sea of black (slice-133
    // headless verification showed a tiny corner diamond at 8:1).
    const distEff = this.dist / (aspect > 1.6 ? Math.sqrt(aspect / 1.6) : 1);
    const cp = Math.cos(this.pitch);
    const eye: [number, number, number] = [
      Math.sin(this.yaw) * cp * distEff,
      Math.sin(this.pitch) * distEff,
      Math.cos(this.yaw) * cp * distEff,
    ];
    const view = mat4LookAt(eye, [0, 0.1, 0], [0, 1, 0]);
    const proj = mat4Perspective(0.9, aspect, 0.1, 100);
    const mvp = mat4Multiply(proj, view);

    gl.clearColor(0.027, 0.035, 0.051, 1.0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);
    gl.useProgram(this.program);
    gl.uniformMatrix4fv(this.uMvpLoc, false, mvp);
    // Normal matrix = view rotation (orthonormal) — upper 3×3 of view.
    const rot = new Float32Array(9);
    rot[0] = view[0]; rot[1] = view[1]; rot[2] = view[2];
    rot[3] = view[4]; rot[4] = view[5]; rot[5] = view[6];
    rot[6] = view[8]; rot[7] = view[9]; rot[8] = view[10];
    gl.uniformMatrix3fv(this.uNormLoc, false, rot);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, this.lutTexture);
    gl.uniform1i(this.uLutLoc, 0);
    gl.bindVertexArray(this.vao);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, this.idxBuf);
    gl.drawElements(gl.TRIANGLES, this.indexCount, gl.UNSIGNED_INT, 0);
  }

  dispose(): void {
    this.resizeObserver?.disconnect();
    this.resizeObserver = null;
    const gl = this.gl;
    if (this.posBuf) gl.deleteBuffer(this.posBuf);
    if (this.normBuf) gl.deleteBuffer(this.normBuf);
    if (this.hBuf) gl.deleteBuffer(this.hBuf);
    if (this.idxBuf) gl.deleteBuffer(this.idxBuf);
    if (this.lutTexture) gl.deleteTexture(this.lutTexture);
    if (this.vao) gl.deleteVertexArray(this.vao);
    if (this.program) gl.deleteProgram(this.program);
  }
}
