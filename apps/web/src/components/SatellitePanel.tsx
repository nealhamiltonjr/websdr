/** SatellitePanel — pass prediction + scheduled recording (slice-86).
 *
 *  Rendered as the Settings "Satellites" section. Prediction math is
 *  server-side SGP4 (slice-79); scheduled jobs run server-side too
 *  (slice-83: IQ recording at AOS−pre-roll, Doppler tuning through
 *  the pass, stop at LOS+post-roll). The observer fix persists in
 *  localStorage; everything else is server state via the API.
 */

import { createSignal, For, onMount, Show, type JSX } from 'solid-js';

import { api, type ReceiverInfo } from '../lib/api';
import {
  createSatelliteJob,
  deleteSatelliteJob,
  formatDoppler,
  formatPassTime,
  ISS_EXAMPLE,
  listSatelliteJobs,
  loadObserver,
  parseTleText,
  predictSatellitePasses,
  saveObserver,
  validateObserver,
  type ObserverLocation,
  type PassPrediction,
  type SatelliteJob,
} from '../lib/satelliteModel';

const inputCls = 'rounded bg-base-800 px-2 py-1 text-sm text-base-100';
const labelCls = 'flex flex-col gap-1 text-[11px] uppercase tracking-wide text-base-400';

export function SatellitePanel(): JSX.Element {
  const [observer, setObserver] = createSignal<ObserverLocation>(loadObserver());
  const [tleText, setTleText] = createSignal(`${ISS_EXAMPLE.tle1}\n${ISS_EXAMPLE.tle2}`);
  const [satName, setSatName] = createSignal(ISS_EXAMPLE.name);
  const [downlinkMhz, setDownlinkMhz] = createSignal('');
  const [minElevation, setMinElevation] = createSignal('10');
  const [passes, setPasses] = createSignal<PassPrediction[]>([]);
  const [jobs, setJobs] = createSignal<SatelliteJob[]>([]);
  const [receivers, setReceivers] = createSignal<ReceiverInfo[]>([]);
  const [receiverId, setReceiverId] = createSignal('');
  const [preRoll, setPreRoll] = createSignal('30');
  const [postRoll, setPostRoll] = createSignal('30');
  const [error, setError] = createSignal<string | null>(null);
  const [notice, setNotice] = createSignal<string | null>(null);
  const [busy, setBusy] = createSignal(false);

  async function refreshJobs(): Promise<void> {
    try {
      setJobs(await listSatelliteJobs());
    } catch {
      /* jobs list is best-effort; prediction still works */
    }
  }

  onMount(async () => {
    await refreshJobs();
    try {
      const rx = await api.listReceivers();
      setReceivers(rx);
      if (rx.length > 0 && !receiverId()) setReceiverId(rx[0].receiver_id);
    } catch {
      /* receiver select stays empty; scheduling reports the error */
    }
  });

  function updateObserver(patch: Partial<ObserverLocation>): void {
    const next = { ...observer(), ...patch };
    setObserver(next);
    if (validateObserver(next) === null) saveObserver(next);
  }

  function currentForm() {
    const obsError = validateObserver(observer());
    if (obsError) throw new Error(obsError);
    const { tle1, tle2 } = parseTleText(tleText());
    const dl = downlinkMhz().trim() === '' ? null : Number(downlinkMhz());
    if (dl !== null && !Number.isFinite(dl)) throw new Error('Downlink must be a number (MHz)');
    const minEl = Number(minElevation());
    if (!Number.isFinite(minEl) || minEl < 0 || minEl > 90) {
      throw new Error('Minimum elevation must be 0–90°');
    }
    return {
      tle1,
      tle2,
      observer: observer(),
      downlinkMhz: dl,
      minElevationDeg: minEl,
      name: satName().trim(),
    };
  }

  async function predict(): Promise<void> {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const resp = await predictSatellitePasses(currentForm());
      setPasses(resp.passes);
      if (resp.passes.length === 0) setNotice('No passes above the elevation limit in the next 24 h.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Prediction failed');
    } finally {
      setBusy(false);
    }
  }

  async function schedule(): Promise<void> {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      if (!receiverId()) throw new Error('Select a receiver to record on');
      const pre = Number(preRoll());
      const post = Number(postRoll());
      if (!Number.isFinite(pre) || pre < 0 || !Number.isFinite(post) || post < 0) {
        throw new Error('Pre/post roll must be ≥ 0 seconds');
      }
      await createSatelliteJob({
        ...currentForm(),
        receiverId: receiverId(),
        preRollS: pre,
        postRollS: post,
      });
      setNotice('Job scheduled — recording starts automatically at AOS−pre-roll.');
      await refreshJobs();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Scheduling failed');
    } finally {
      setBusy(false);
    }
  }

  async function removeJob(job: SatelliteJob): Promise<void> {
    if (!confirm(`Delete scheduled job "${job.name || job.id}"?`)) return;
    try {
      await deleteSatelliteJob(job.id);
      await refreshJobs();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Delete failed');
    }
  }

  const num = (v: string) => (v === '' ? Number.NaN : Number(v));

  return (
    <div class="space-y-5">
      <Show when={error()}>
        <p class="text-xs text-rose-450">{error()}</p>
      </Show>
      <Show when={notice()}>
        <p class="text-xs text-cyan-300">{notice()}</p>
      </Show>

      <section class="space-y-2">
        <h3 class="text-xs font-semibold uppercase tracking-wide text-base-300">Observer location</h3>
        <div class="flex flex-wrap gap-2">
          <label class={labelCls}>
            Latitude (°)
            <input
              class={inputCls}
              type="number"
              step="0.0001"
              value={observer().lat}
              onInput={(e) => updateObserver({ lat: num(e.currentTarget.value) })}
            />
          </label>
          <label class={labelCls}>
            Longitude (°)
            <input
              class={inputCls}
              type="number"
              step="0.0001"
              value={observer().lon}
              onInput={(e) => updateObserver({ lon: num(e.currentTarget.value) })}
            />
          </label>
          <label class={labelCls}>
            Altitude (m)
            <input
              class={inputCls}
              type="number"
              step="1"
              value={observer().alt_m}
              onInput={(e) => updateObserver({ alt_m: num(e.currentTarget.value) })}
            />
          </label>
        </div>
        <p class="text-[11px] text-base-400">Saved in this browser when valid.</p>
      </section>

      <section class="space-y-2">
        <h3 class="text-xs font-semibold uppercase tracking-wide text-base-300">Satellite</h3>
        <div class="flex flex-wrap items-end gap-2">
          <label class={labelCls}>
            Name
            <input
              class={inputCls}
              placeholder="ISS (ZARYA)"
              value={satName()}
              onInput={(e) => setSatName(e.currentTarget.value)}
            />
          </label>
          <label class={labelCls}>
            Downlink (MHz, optional)
            <input
              class={inputCls}
              type="number"
              step="0.001"
              placeholder="137.620"
              value={downlinkMhz()}
              onInput={(e) => setDownlinkMhz(e.currentTarget.value)}
            />
          </label>
          <label class={labelCls}>
            Min elevation (°)
            <input
              class={inputCls}
              type="number"
              step="1"
              value={minElevation()}
              onInput={(e) => setMinElevation(e.currentTarget.value)}
            />
          </label>
          <button
            type="button"
            class="rounded bg-base-800 px-2 py-1 text-sm text-base-100"
            onClick={() => {
              setTleText(`${ISS_EXAMPLE.tle1}\n${ISS_EXAMPLE.tle2}`);
              setSatName(ISS_EXAMPLE.name);
            }}
          >
            Load ISS demo TLE
          </button>
        </div>
        <textarea
          class={`${inputCls} w-full font-mono text-xs`}
          rows={3}
          spellcheck={false}
          placeholder={'Paste a two-line element set (TLE)…'}
          value={tleText()}
          onInput={(e) => setTleText(e.currentTarget.value)}
        />
        <button
          type="button"
          disabled={busy()}
          onClick={() => void predict()}
          class="rounded bg-base-800 px-3 py-1 text-sm text-base-100 disabled:opacity-50"
        >
          Predict passes (24 h)
        </button>
        <Show when={passes().length > 0}>
          <div class="overflow-x-auto">
            <table class="w-full text-left text-xs text-base-200">
              <thead>
                <tr class="text-base-400">
                  <th class="pr-3 py-1">AOS</th>
                  <th class="pr-3 py-1">LOS</th>
                  <th class="pr-3 py-1">Max el</th>
                  <th class="pr-3 py-1">AOS az</th>
                  <th class="pr-3 py-1">LOS az</th>
                  <th class="py-1">Doppler @TCA</th>
                </tr>
              </thead>
              <tbody>
                <For each={passes()}>
                  {(p) => (
                    <tr>
                      <td class="pr-3 py-1">{formatPassTime(p.aos_utc)}</td>
                      <td class="pr-3 py-1">{formatPassTime(p.los_utc)}</td>
                      <td class="pr-3 py-1">{p.max_elevation_deg.toFixed(1)}°</td>
                      <td class="pr-3 py-1">{p.aos_azimuth_deg.toFixed(0)}°</td>
                      <td class="pr-3 py-1">{p.los_azimuth_deg.toFixed(0)}°</td>
                      <td class="py-1">{formatDoppler(p.doppler_tca_hz)}</td>
                    </tr>
                  )}
                </For>
              </tbody>
            </table>
          </div>
        </Show>
      </section>

      <section class="space-y-2">
        <h3 class="text-xs font-semibold uppercase tracking-wide text-base-300">
          Scheduled recording
        </h3>
        <div class="flex flex-wrap items-end gap-2">
          <label class={labelCls}>
            Receiver
            <select
              class={inputCls}
              value={receiverId()}
              onChange={(e) => setReceiverId(e.currentTarget.value)}
            >
              <Show
                when={receivers().length > 0}
                fallback={<option value="">(no receivers)</option>}
              >
                <For each={receivers()}>
                  {(r) => <option value={r.receiver_id}>{r.receiver_id}</option>}
                </For>
              </Show>
            </select>
          </label>
          <label class={labelCls}>
            Pre-roll (s)
            <input
              class={inputCls}
              type="number"
              min="0"
              value={preRoll()}
              onInput={(e) => setPreRoll(e.currentTarget.value)}
            />
          </label>
          <label class={labelCls}>
            Post-roll (s)
            <input
              class={inputCls}
              type="number"
              min="0"
              value={postRoll()}
              onInput={(e) => setPostRoll(e.currentTarget.value)}
            />
          </label>
          <button
            type="button"
            disabled={busy()}
            onClick={() => void schedule()}
            class="rounded bg-base-800 px-3 py-1 text-sm text-base-100 disabled:opacity-50"
          >
            Schedule job
          </button>
        </div>
        <p class="text-[11px] text-base-400">
          At AOS−pre-roll the server starts IQ recording on the receiver, Doppler-tunes it
          through the pass (when a downlink is set), and stops at LOS+post-roll.
        </p>
        <Show when={jobs().length > 0}>
          <ul class="space-y-1 text-xs text-base-200">
            <For each={jobs()}>
              {(job) => (
                <li class="flex items-center gap-2">
                  <span class="flex-1">
                    {job.name || '(unnamed)'} · {job.receiver_id} · {job.state}
                    {job.next_pass
                      ? ` · next AOS ${formatPassTime(job.next_pass.aos_utc)} (max ${job.next_pass.max_elevation_deg.toFixed(0)}°)`
                      : ' · no upcoming pass'}
                    {job.last_error ? ` · error: ${job.last_error}` : ''}
                  </span>
                  <button
                    type="button"
                    class="rounded bg-base-800 px-2 py-0.5 text-rose-450"
                    onClick={() => void removeJob(job)}
                  >
                    Delete
                  </button>
                </li>
              )}
            </For>
          </ul>
        </Show>
      </section>
    </div>
  );
}
