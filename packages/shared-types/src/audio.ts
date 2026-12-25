/** Audio frame — emitted alongside FFT frames over the same WebSocket.
 *
 *  Wire format v3 (binary, little-endian):
 *    Header (36 bytes):
 *      u32 magic = 0x41554449 ("AUDI")
 *      u32 version = 3
 *      u32 sampleRate   (Hz, e.g. 8000)
 *      u32 frameCount   (number of PCM samples in the frame — for Opus
 *                        frames this is the decoded sample count, NOT
 *                        the packet byte length)
 *      u32 codec        (0 = PCM int16 mono, 1 = Opus packet)
 *      u64 seq          (per-receiver audio sequence; gaps = loss)
 *      u64 sampleIndex  (index of first sample in this frame, source clock)
 *    Body: PCM → frameCount * 2 bytes int16 mono LE.
 *          Opus → one Opus packet (frameCount samples when decoded).
 *
 *  v2 added seq/sampleIndex; v3 (slice-74) adds the codec discriminator
 *  so sessions can fan out one Opus encode (~24 kbps) instead of raw PCM
 *  (128 kbps at 8 kHz) per listener. Mono only for now.
 */

export type AudioCodec = 'pcm' | 'opus';

export interface AudioFrame {
  /** Sample rate of the audio, Hz. */
  sampleRate: number;
  /** Raw Int16 PCM samples (PCM frames; empty for Opus frames). */
  samples: Int16Array;
  /** Codec of `packet`/`samples` on this frame. */
  codec: AudioCodec;
  /** Opus packet bytes (Opus frames only; undefined for PCM). */
  packet?: Uint8Array;
  /** Per-receiver audio sequence number (0-based, increments per frame). */
  seq: number;
  /** Source-clock index of the first sample in this frame. */
  sampleIndex: number;
}

export const AUDIO_HEADER_MAGIC = 0x41554449; // "AUDI"
export const AUDIO_HEADER_VERSION = 3;
export const AUDIO_HEADER_SIZE_BYTES = 36;

export const AUDIO_OFFSET = {
  magic: 0,
  version: 4,
  sampleRate: 8,
  frameCount: 12,
  codec: 16,
  seq: 20,
  sampleIndex: 28,
} as const;
