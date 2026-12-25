/** Satellite passes + scheduled recording (slice-86).
 *
 *  Pure-logic layer for the Settings → Satellites panel: TLE parsing,
 *  request builders (mirroring the server's SatellitePassRequest /
 *  SatelliteJobRequest), observer-location persistence, and thin
 *  fetch wrappers over /api/satellites/*. Prediction math itself is
 *  server-side SGP4 (slice-79); scheduled recording is slice-83.
 */

export interface PassPrediction {
  satellite_name: string;
  aos_utc: string;
  los_utc: string;
  tca_utc: string;
  max_elevation_deg: number;
  aos_azimuth_deg: number;
  los_azimuth_deg: number;
  doppler_aos_hz: number | null;
  doppler_tca_hz: number | null;
  doppler_los_hz: number | null;
}

export interface PassesResponse {
  satellite_name: string;
  observer: { lat: number; lon: number; alt_m: number };
  passes: PassPrediction[];
}

export interface SatelliteJob {
  id: string;
  name: string;
  receiver_id: string;
  lat: number;
  lon: number;
  alt_m: number;
  downlink_hz: number | null;
  min_elevation_deg: number;
  pre_roll_s: number;
  post_roll_s: number;
  enabled: boolean;
  state: string;
  next_pass: PassPrediction | null;
  last_error: string;
}

export interface ObserverLocation {
  lat: number;
  lon: number;
  alt_m: number;
}

export const OBSERVER_STORAGE_KEY = 'owrx-sat-observer';

/** Greenwich-ish default; the panel persists the operator's own fix. */
export const DEFAULT_OBSERVER: ObserverLocation = { lat: 51.5, lon: -0.12, alt_m: 0 };

/** Classic ISS example TLE (2008 epoch) used across the test suite —
 *  fine for demonstrating the workflow; real passes need a fresh TLE. */
export const ISS_EXAMPLE = {
  name: 'ISS (ZARYA)',
  tle1: '1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927',
  tle2: '2 25544  51.6416 247.4627 0006703  69.9862  25.2906 15.72125391563537',
};

type StorageLike = Pick<Storage, 'getItem' | 'setItem'>;

function defaultStorage(): StorageLike | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null;
  } catch {
    return null; // privacy mode / node test env
  }
}

export function loadObserver(storage: StorageLike | null = defaultStorage()): ObserverLocation {
  if (!storage) return { ...DEFAULT_OBSERVER };
  try {
    const raw = storage.getItem(OBSERVER_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_OBSERVER };
    const parsed = JSON.parse(raw) as Partial<ObserverLocation>;
    const obs: ObserverLocation = {
      lat: Number(parsed.lat),
      lon: Number(parsed.lon),
      alt_m: Number(parsed.alt_m ?? 0),
    };
    return validateObserver(obs) === null ? obs : { ...DEFAULT_OBSERVER };
  } catch {
    return { ...DEFAULT_OBSERVER };
  }
}

export function saveObserver(
  obs: ObserverLocation,
  storage: StorageLike | null = defaultStorage(),
): void {
  if (!storage) return;
  try {
    storage.setItem(OBSERVER_STORAGE_KEY, JSON.stringify(obs));
  } catch {
    /* persistence is best-effort */
  }
}

/** Returns an error string, or null when the observer fix is usable. */
export function validateObserver(obs: ObserverLocation): string | null {
  if (!Number.isFinite(obs.lat) || obs.lat < -90 || obs.lat > 90) {
    return 'Latitude must be between -90 and 90';
  }
  if (!Number.isFinite(obs.lon) || obs.lon < -180 || obs.lon > 180) {
    return 'Longitude must be between -180 and 180';
  }
  if (!Number.isFinite(obs.alt_m)) return 'Altitude must be a number (metres)';
  return null;
}

/** Parse pasted TLE text: accepts a bare line pair or a name line + pair. */
export function parseTleText(text: string): { tle1: string; tle2: string } {
  const lines = text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.length > 0);
  const i1 = lines.findIndex((l) => l.startsWith('1'));
  const i2 = lines.findIndex((l, i) => i > i1 && l.startsWith('2'));
  if (i1 < 0 || i2 < 0) {
    throw new Error('TLE needs two lines starting with "1" and "2"');
  }
  const tle1 = lines[i1];
  const tle2 = lines[i2];
  if (tle1.length < 69 || tle2.length < 69) {
    throw new Error('TLE lines look truncated (each must be at least 69 characters)');
  }
  return { tle1, tle2 };
}

export function mhzToHz(mhz: number | null | undefined): number | null {
  if (mhz === null || mhz === undefined || !Number.isFinite(mhz) || mhz <= 0) return null;
  return Math.round(mhz * 1_000_000);
}

export interface PassesForm {
  tle1: string;
  tle2: string;
  observer: ObserverLocation;
  downlinkMhz?: number | null;
  minElevationDeg?: number;
  hours?: number;
  name?: string;
}

export function buildPassesRequest(form: PassesForm): Record<string, unknown> {
  const body: Record<string, unknown> = {
    tle1: form.tle1,
    tle2: form.tle2,
    lat: form.observer.lat,
    lon: form.observer.lon,
    alt_m: form.observer.alt_m,
    min_elevation_deg: form.minElevationDeg ?? 10,
    hours: form.hours ?? 24,
    name: form.name ?? '',
  };
  const dl = mhzToHz(form.downlinkMhz);
  if (dl !== null) body.downlink_hz = dl;
  return body;
}

export interface JobForm extends PassesForm {
  receiverId: string;
  preRollS?: number;
  postRollS?: number;
}

export function buildJobRequest(form: JobForm): Record<string, unknown> {
  const body = buildPassesRequest(form);
  delete body.hours;
  body.receiver_id = form.receiverId;
  body.pre_roll_s = form.preRollS ?? 30;
  body.post_roll_s = form.postRollS ?? 30;
  return body;
}

/** ISO instant → short local readout ("26 Dec 02:05:30"). */
export function formatPassTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

export function formatDoppler(hz: number | null): string {
  if (hz === null || !Number.isFinite(hz)) return '—';
  const sign = hz >= 0 ? '+' : '−';
  return `${sign}${(Math.abs(hz) / 1000).toFixed(1)} kHz`;
}

async function postJson(path: string, body: unknown): Promise<Record<string, unknown>> {
  const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const detail = (await res.json().catch(() => ({}))).detail ?? `HTTP ${res.status}`;
    throw new Error(String(detail));
  }
  return (await res.json()) as Record<string, unknown>;
}

export async function predictSatellitePasses(form: PassesForm): Promise<PassesResponse> {
  return (await postJson('/api/satellites/passes', buildPassesRequest(form))) as unknown as PassesResponse;
}

export async function listSatelliteJobs(): Promise<SatelliteJob[]> {
  const res = await fetch('/api/satellites/jobs');
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return ((await res.json()).jobs ?? []) as SatelliteJob[];
}

export async function createSatelliteJob(form: JobForm): Promise<SatelliteJob> {
  return (await postJson('/api/satellites/jobs', buildJobRequest(form))) as unknown as SatelliteJob;
}

export async function deleteSatelliteJob(jobId: string): Promise<void> {
  const res = await fetch(`/api/satellites/jobs/${encodeURIComponent(jobId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
}
