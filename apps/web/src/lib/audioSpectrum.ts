/** Audio spectrum history for the 3D terrain viz (slice-133).
 *
 *  Pure/deterministic core: 256-point radix-2 FFT magnitudes (dBFS)
 *  over a sliding 128-sample hop, accumulated into a ring of recent
 *  spectra truncated at a maximum display frequency. Unit-tested in
 *  audioSpectrum.test.ts (known-tone fixtures).
 */

export const TERRAIN_FFT_SIZE = 256;
export const TERRAIN_HOP = 128;

const _twiddles = new Map<number, { re: Float32Array; im: Float32Array }>();

function twiddles(n: number): { re: Float32Array; im: Float32Array } {
  let t = _twiddles.get(n);
  if (!t) {
    t = { re: new Float32Array(n / 2), im: new Float32Array(n / 2) };
    for (let k = 0; k < n / 2; k++) {
      const a = (-2 * Math.PI * k) / n;
      t.re[k] = Math.cos(a);
      t.im[k] = Math.sin(a);
    }
    _twiddles.set(n, t);
  }
  return t;
}

/** In-place iterative radix-2 FFT (complex interleaved re/im arrays). */
export function fftInPlace(re: Float32Array, im: Float32Array): void {
  const n = re.length;
  // Bit-reversal permutation.
  for (let i = 1, j = 0; i < n; i++) {
    let bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) {
      const tr = re[i];
      re[i] = re[j];
      re[j] = tr;
      const ti = im[i];
      im[i] = im[j];
      im[j] = ti;
    }
  }
  const tw = twiddles(n);
  for (let len = 2; len <= n; len <<= 1) {
    const step = n / len;
    for (let i = 0; i < n; i += len) {
      for (let k = 0; k < len / 2; k++) {
        const wr = tw.re[k * step];
        const wi = tw.im[k * step];
        const a = i + k;
        const b = i + k + len / 2;
        const xr = re[b] * wr - im[b] * wi;
        const xi = re[b] * wi + im[b] * wr;
        re[b] = re[a] - xr;
        im[b] = im[a] - xi;
        re[a] += xr;
        im[a] += xi;
      }
    }
  }
}

const _hannCache = new Map<number, Float32Array>();

function hannWindow(n: number): Float32Array {
  let w = _hannCache.get(n);
  if (!w) {
    w = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      w[i] = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / (n - 1));
    }
    _hannCache.set(n, w);
  }
  return w;
}

/** Magnitude spectrum (dBFS) of one windowed frame. Sine amplitude A
 *  at a bin centre reads back ≈ 20·log10(A) dBFS (coherent gain of
 *  the Hann window compensated by the ×2/N-only normalization of a
 *  real sine's single-sided peak... Hann ENBW correction included). */
export function fftMagnitudesDb(samples: Float32Array): Float32Array {
  const n = samples.length;
  const win = hannWindow(n);
  const re = new Float32Array(n);
  const im = new Float32Array(n);
  for (let i = 0; i < n; i++) re[i] = samples[i] * win[i];
  fftInPlace(re, im);
  const out = new Float32Array(n / 2 + 1);
  // Hann coherent gain = 0.5 → single-sided sine peak ≈ A·N/4·... use
  // magnitude·4/N so a full-scale sine reads ≈ 0 dBFS.
  for (let k = 0; k <= n / 2; k++) {
    const mag = Math.hypot(re[k], im[k]) * (4 / n);
    out[k] = 20 * Math.log10(Math.max(mag, 1e-7));
  }
  return out;
}

/** Ring of recent audio spectra (oldest → newest linearised). */
export class AudioSpectrumHistory {
  private ring: Float32Array[] = [];
  private pending = new Float32Array(0);
  cols = 0;
  sampleRate = 0;

  constructor(
    readonly maxFreqHz: number = 2000,
    readonly maxRows: number = 64,
  ) {}

  /** Feed PCM int16 samples; returns true when a new row was produced. */
  pushSamples(samples: Int16Array, sampleRate: number): boolean {
    if (sampleRate > 0) this.sampleRate = sampleRate;
    if (samples.length === 0) return false;
    const merged = new Float32Array(this.pending.length + samples.length);
    merged.set(this.pending, 0);
    for (let i = 0; i < samples.length; i++) {
      merged[this.pending.length + i] = samples[i] / 32768;
    }
    let produced = false;
    let off = 0;
    while (merged.length - off >= TERRAIN_FFT_SIZE) {
      const mags = fftMagnitudesDb(merged.subarray(off, off + TERRAIN_FFT_SIZE));
      this.pushRow(mags);
      produced = true;
      off += TERRAIN_HOP;
    }
    this.pending = merged.slice(off);
    return produced;
  }

  private pushRow(mags: Float32Array): void {
    const binHz = this.sampleRate > 0 ? this.sampleRate / TERRAIN_FFT_SIZE : 0;
    const cols = binHz > 0
      ? Math.min(mags.length, Math.floor(this.maxFreqHz / binHz) + 1)
      : mags.length;
    this.cols = cols;
    this.ring.push(mags.slice(0, cols));
    if (this.ring.length > this.maxRows) this.ring.shift();
  }

  /** Linearised grid (rows × cols, oldest first) for the renderer. */
  snapshot(): { cols: number; rows: number; data: Float32Array } {
    const rows = this.ring.length;
    const cols = this.cols;
    const data = new Float32Array(rows * cols).fill(-120);
    for (let r = 0; r < rows; r++) {
      data.set(this.ring[r], r * cols);
    }
    return { cols, rows, data };
  }
}
