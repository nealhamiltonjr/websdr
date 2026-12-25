/** Audio frame — emitted alongside FFT frames over the same WebSocket.
 *
 *  Wire format v2 (binary, little-endian):
 *    Header (32 bytes):
 *      u32 magic = 0x41554449 ("AUDI")
 *      u32 version = 2
 *      u32 sampleRate   (Hz, e.g. 8000)
 *      u32 frameCount   (number of s16 samples in the body)
 *      u64 seq          (per-receiver audio sequence; gaps = loss)
 *      u64 sampleIndex  (index of first sample in this frame, source clock)
 *    Body: frameCount * 2 bytes of int16 PCM, mono, little-endian.
 *
 *  v2 (slice-70) adds seq/sampleIndex so the client can measure jitter
 *  and loss and schedule playout against the source clock instead of
 *  arrival time. Mono only for now; stereo arrives with FM-stereo work.
 */

export interface AudioFrame {
  /** Sample rate of the PCM data, Hz. */
  sampleRate: number;
  /** Raw Int16 PCM samples, mono. Length = frameCount. */
  samples: Int16Array;
  /** Per-receiver audio sequence number (0-based, increments per frame). */
  seq: number;
  /** Source-clock index of the first sample in this frame. */
  sampleIndex: number;
}

export const AUDIO_HEADER_MAGIC = 0x41554449; // "AUDI"
export const AUDIO_HEADER_VERSION = 2;
export const AUDIO_HEADER_SIZE_BYTES = 32;

export const AUDIO_OFFSET = {
  magic: 0,
  version: 4,
  sampleRate: 8,
  frameCount: 12,
  seq: 16,
  sampleIndex: 24,
} as const;
