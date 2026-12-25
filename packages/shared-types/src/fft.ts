/** FFT frame — emitted at ~10–50 fps per receiver over WebSocket.
 *
 *  Wire format v2 (binary, little-endian):
 *    Header (56 bytes):
 *      u32 magic = 0x4f465257 ("WRFO")
 *      u32 version = 2
 *      u32 receiverIdHash       (low 32 bits of a hash; full id in metadata)
 *      u64 centerFreq (Hz)      — u64: float32 quantized tuning above ~16 MHz
 *      u64 sampleRate (Hz)
 *      u64 seq                  (per-receiver FFT sequence; gaps = loss/drops)
 *      u64 sampleIndex          (source-clock index of the window's first sample)
 *      f32 minDb
 *      f32 maxDb
 *      u32 binCount
 *    Body: binCount * sizeof(i16) — power in centi-dB (dB × 100), already
 *    fftshifted (leftmost = lowest freq).
 *
 *  Notes:
 *    - `timestamp` is still stamped on arrival (performance.now) for
 *      display-age estimates; `seq`/`sampleIndex` carry the source timing.
 *    - The full `receiverId` string is NOT in the binary frame. Clients
 *      match it to the metadata they received earlier via the hash.
 *
 *  See `apps/web/src/sessions/ReceiverSession.ts` → `parseFFTFrame`
 *  (dequantizes int16 centi-dB into the Float32Array the renderers use).
 */

export interface FFTFrame {
  receiverId: string;
  timestamp: number;       // ms (performance.now-aligned, stamped on arrival)
  centerFreq: number;      // Hz
  sampleRate: number;      // Hz
  seq: number;             // per-receiver FFT sequence number
  sampleIndex: number;     // source-clock index of first sample in window
  bins: Float32Array;      // power in dBFS, length = binCount
  minDb: number;
  maxDb: number;
}

/** Header layout for the binary wire format. */
export const FFT_HEADER_MAGIC = 0x4f465257;
export const FFT_HEADER_VERSION = 2;
export const FFT_HEADER_SIZE_BYTES = 56;

/** Field offsets within the 56-byte v2 header (little-endian). */
export const FFT_OFFSET = {
  magic: 0,
  version: 4,
  receiverIdHash: 8,
  centerFreq: 12,
  sampleRate: 20,
  seq: 28,
  sampleIndex: 36,
  minDb: 44,
  maxDb: 48,
  binCount: 52,
} as const;

// ============================================================================
// Secondary FFT — slice-22 (federation polish)
//
// The OpenWebRX federation protocol carries TWO FFT streams per receiver:
//   - Type 0x01: primary (wideband) FFT — the main waterfall.
//   - Type 0x03: secondary (narrowband, demod-channel) FFT — the
//     "channel scope" view, showing the FSK tones of the active
//     digital-mode channel in a tight zoom.
//
// Slice-14 STATUS.md listed "secondary-demod forwarding for
// openwebrx_remote (Type 0x03 secondary FFT frames still skipped in
// the federation client)" as an open item. This slice closes it: the
// federation client decodes the 0x03 frame, the session repacks it
// as a "WRSF" wire frame, and the frontend can render a secondary
// waterfall alongside the primary.
//
// The wire format mirrors the primary FFT (56-byte v2 header + bin body)
// with a distinct magic so the client's WS demux can route it. The
// center_freq / sample_rate fields describe the SECONDARY channel
// (the demod channel — typically much narrower than the wideband
// span; e.g. for FT8 at 14.074 MHz the secondary span is ~250 Hz
// around the dial frequency, while the primary span is whatever the
// remote SDR covers, e.g. 2.4 MHz around 14.150 MHz).
// ============================================================================

export const SECONDARY_FFT_HEADER_MAGIC = 0x46535257;  // "WRSF"
export const SECONDARY_FFT_HEADER_VERSION = 2;
export const SECONDARY_FFT_HEADER_SIZE_BYTES = 56;

/** Secondary FFT frame — emitted at the secondary FFT rate (typically
 *  matches the primary FFT rate, but on a much narrower span).
 *
 *  Same v2 wire format as FFTFrame (56-byte header + int16 centi-dB
 *  body), distinct magic so the frontend WS demux routes it to a
 *  separate stream. */
export interface SecondaryFFTFrame {
  receiverId: string;
  timestamp: number;
  /** The center frequency of the demod channel (Hz). */
  centerFreq: number;
  /** The sample rate of the demod channel (Hz) — typically much
   *  narrower than the primary FFT's sample_rate. */
  sampleRate: number;
  seq: number;
  sampleIndex: number;
  bins: Float32Array;
  minDb: number;
  maxDb: number;
}

/** Field offsets within the 56-byte secondary header (same layout
 *  as FFT_OFFSET — repeated here so the shared-types module is the
 *  single source of truth for the wire format). */
export const SECONDARY_FFT_OFFSET = {
  magic: 0,
  version: 4,
  receiverIdHash: 8,
  centerFreq: 12,
  sampleRate: 20,
  seq: 28,
  sampleIndex: 36,
  minDb: 44,
  maxDb: 48,
  binCount: 52,
} as const;
