/** SMeterViz — signal strength gauge (analog-style S-meter, also numeric).
 *
 * Slice-6.2 (linked readout): when the cursor hovers over a sibling FFT
 * canvas of the same receiver (cursor published on the session's
 * cursorStream), the S-Meter reads the bin value AT that frequency
 * instead of the median dBFS across the whole span. A small "cursor"
 * / "tuned" badge in the header tells the user which mode is active.
 *
 * The cursor is per-receiver (cursorStream is a session-level Subject),
 * so two receivers each with their own S-Meter stay independent — the
 * hover only affects the receiver whose canvas the cursor is over.
 */

import { createSignal, onCleanup, onMount, Show } from 'solid-js';
import { receiverRegistry } from '../sessions/ReceiverSession';
import { registerViz, type VizProps } from './registry';
import { inSpan, passbandAround, type FreqAxis } from './freqAxis';
import { bandPowerDb, fullScaleRefDb, isDbmFrame } from '../lib/signalLevel';

export interface SMeterConfig {
  /** Show analog needle style in addition to numeric. */
  analog?: boolean;
  /** When true, the S-Meter follows the cursor when one is active. */
  followCursor?: boolean;
}

const DEFAULTS: Required<SMeterConfig> = {
  analog: true,
  followCursor: true,
};

/** S9 reference and dB-per-S-unit below S9 — IARU Region 1 convention
 *  (-73 dBm into 50 Ω) for calibrated dBm (slice-73 measured profiles).
 *  Slice-145: the uncalibrated path now reads passband-summed dBFS
 *  (slice-144), where a full-scale tone in the passband is ≈0 dBFS
 *  and Kiwi-class noise floors sit ≈−37 dBFS — the old −73 reference
 *  pinned every reading at S15. Uncalibrated S9 is taken as
 *  −20 dBFS (a strong signal), so noise reads ≈S6 and strong
 *  carriers ≈S9–S10. The numeric readout stays labelled dBFS. */
const S9_REF_DBM = -73;
const S9_REF_DBFS = -20;
const DB_PER_S_UNIT = 6;

/** Level → S-units, capped S0..S9+40 (displayed as S15 max). */
function levelToSUnits(level: number, calibrated: boolean): number {
  const ref = calibrated ? S9_REF_DBM : S9_REF_DBFS;
  const sUnits = (level - ref) / DB_PER_S_UNIT + 9;
  return Math.max(0, Math.min(15, sUnits));
}

function SMeterViz(props: VizProps): import('solid-js').JSX.Element {
  const [signal, setSignal] = createSignal<number>(0); // S-units, 0–9 + dB above
  const [isDbm, setIsDbm] = createSignal(false);
  const [rms, setRms] = createSignal<number>(-100); // dBm (calibrated) or dBFS
  const [source, setSource] = createSignal<'tuned' | 'cursor'>('tuned');
  const [cal, setCal] = createSignal<{ offsetDb: number; measured: boolean } | null>(null);

  onMount(() => {
    const session = receiverRegistry.getOrCreate(props.receiverId);
    const applyCal = (
      m: { calibration?: { offsetDb: number; measured: boolean } } | null,
    ) => {
      if (m?.calibration) {
        setCal({ offsetDb: m.calibration.offsetDb, measured: m.calibration.measured });
      }
    };
    applyCal(session.getCurrentMetadata());
    const unsubMeta = session.metadataStream.subscribe(applyCal);
    let lastCursor: number | null = null;
    let lastFrame: { axis: FreqAxis; bins: Float32Array; dbm: boolean } | null = null;

    const recompute = () => {
      if (lastFrame === null) return;
      const meta = session.getCurrentMetadata();
      const c = cal();
      const offset = c?.measured && !lastFrame.dbm ? c.offsetDb : 0;
      const { axis, bins } = lastFrame;
      const dbm = lastFrame.dbm;
      setIsDbm(dbm);
      // Remote display frames are already scaled by the upstream server.
      const ref =
        dbm || String(meta?.source.type) === 'openwebrx_remote' ? 0 : fullScaleRefDb(bins.length);
      // Power in the mode's passband, at the cursor if there is one,
      // otherwise at the tuned frequency.
      const read = (hz: number): number | null => {
        const [lo, hi] = passbandAround(meta?.mode, hz);
        return bandPowerDb(bins, axis.centerHz, axis.sampleRateHz, lo, hi);
      };
      const atCursor =
        lastCursor !== null && inSpan(axis, lastCursor) ? read(lastCursor) : null;
      const v = atCursor ?? read(meta?.frequency ?? axis.centerHz);
      if (v === null) return;
      const level = v - ref + offset;
      setRms(level);
      setSignal(levelToSUnits(level, dbm || (c?.measured ?? false)));
      setSource(atCursor !== null ? 'cursor' : 'tuned');
    };

    const unsubFft = session.fftStream.subscribe((frame) => {
      const axis: FreqAxis = {
        centerHz: frame.centerFreq,
        sampleRateHz: frame.sampleRate,
      };
      lastFrame = { axis, bins: frame.bins, dbm: isDbmFrame(frame.minDb, frame.maxDb) };
      recompute();
    });

    const unsubCursor = session.cursorStream.subscribe((c) => {
      lastCursor = c ? c.hz : null;
      recompute();
    });

    onCleanup(() => {
      unsubFft();
      unsubCursor();
      unsubMeta();
    });
  });

  const cfg = { ...DEFAULTS, ...((props.config ?? {}) as SMeterConfig) };

  return (
    <div class="flex h-full w-full flex-col items-center justify-center bg-base-900 p-2">
      <div class="flex items-center gap-2">
        <div class="font-mono text-sm text-base-300">S-METER</div>
        <Show when={cfg.followCursor}>
          <div
            class="rounded px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider"
            classList={{
              'bg-cyan-500/20 text-cyan-300': source() === 'cursor',
              'bg-base-800 text-base-400': source() === 'tuned',
            }}
          >
            {source()}
          </div>
        </Show>
      </div>
      <div class="font-mono text-3xl font-bold text-amber-450">
        S{signal().toFixed(1)}
      </div>
      <div class="font-mono text-xs text-base-400">
        {rms().toFixed(1)} {isDbm() ? 'dBm' : cal()?.measured ? 'dBm (cal)' : 'dBFS'}
      </div>
      {cfg.analog && (
        <div class="mt-2 h-2 w-full overflow-hidden rounded bg-base-800">
          <div
            class="h-full bg-gradient-to-r from-cyan-450 to-amber-450"
            style={{ width: `${(signal() / 12) * 100}%` }}
          />
        </div>
      )}
    </div>
  );
}

registerViz({
  type: 'smeter',
  displayName: 'S-Meter',
  icon: 'gauge',
  defaultWidth: 200,
  defaultHeight: 120,
  live: true,
  component: SMeterViz,
});

export default SMeterViz;
