/** Typed REST client for the OpenWebRX+ backend (apps/server api/rest.py).
 *
 *  Everything here is a thin, promise-based wrapper around the REST API.
 *  No streams — those live on the WebSocket (see workers/sdr.shared-worker.ts).
 *  Components import from this module instead of hand-rolling `fetch` calls
 *  so the wire shapes stay in one place.
 *
 *  Wire shapes mirror:
 *    - GET  /api/sources                  → SourceManifest[]
 *    - GET  /api/hardware                 → HardwareDevice[]
 *    - GET  /api/fixtures                 → IqFixture[]
 *    - GET  /api/decoders                 → DecoderManifest[]
 *    - GET  /api/directory/{kiwi|receiverbook} → DirectoryResponse
 *    - GET  /api/receivers                → ReceiverInfo[]
 *    - POST /api/receivers                → CreateReceiverResponse
 *    - DELETE /api/receivers/{id}         → 204
 *    - GET  /api/receivers/{id}/decoders  → DecoderStatus[]
 *    - POST /api/receivers/{id}/decoders  → { name, attached }
 *    - DELETE /api/receivers/{id}/decoders/{name} → 204
 */

// ---- Types -----------------------------------------------------------------

/** One entry of GET /api/sources — the server's SourceManifest.to_dict(). */
export interface SourceManifest {
  source_type: string;
  label: string;
  sdk: string;
  hardware_required: boolean;
  default_sample_rate: number;
  sample_rate_range: [number, number];
  gain_range: [number, number] | null;
  supports_bias_tee: boolean;
  supports_agc: boolean;
  description: string;
}

/** One entry of GET /api/hardware — a locally detected SDR. */
export interface HardwareDevice {
  driver: string;
  label: string;
  serial: string | null;
  transport: string;
  endpoint: string | null;
  index: number;
  details: Record<string, unknown>;
}

/** One entry of GET /api/directory/{provider} — a public remote receiver. */
export interface RemoteReceiver {
  directory: string;
  source_type: string;
  id: string;
  name: string;
  url: string;
  lat: number | null;
  lon: number | null;
  users: string | null;
  online: boolean;
  extra?: Record<string, unknown>;
}

export interface DirectoryResponse {
  directory: string;
  count: number;
  receivers: RemoteReceiver[];
}

/** One baked IQ fixture from GET /api/fixtures — replayable via the file source. */
export interface IqFixture {
  name: string;
  path: string;
  sample_rate: number | null;
  center_freq: number | null;
  description: string | null;
  label: string | null;
}

/** One decoder plugin from GET /api/decoders (ADR-003). */
export interface DecoderManifest {
  name: string;
  version: string;
  label: string;
  tap_point: 'rf_band' | 'audio_band';
  description: string;
  required_sample_rate: number | null;
  events: string[];
}

/** Live state of one attached decoder (GET /api/receivers/{id}/decoders). */
export interface DecoderStatus {
  name: string;
  [key: string]: unknown;
}

/** Live connection health from GET /api/receivers (slice-99). */
export interface ConnectionStatusInfo {
  state: 'streaming' | 'stale' | 'error' | 'idle' | string;
  error: string | null;
  last_frame_age_s: number | null;
  fft_frames: number;
  audio_frames: number;
  /** Slice-161: human explanation of the current state. */
  detail?: string;
  stage?: string | null;
  stage_since_s?: number | null;
  last_error?: string | null;
  reconnect?: { attempt: number; next_in_s: number } | null;
}

export interface ReceiverInfo {
  receiver_id: string;
  center_freq: number;
  sample_rate: number;
  mode: string;
  source: { type: string; label: string; sampleRate: number; endpoint?: string | null };
  connection?: ConnectionStatusInfo | null;
}

/** One receiver entry in GET /api/connections (slice-107). */
export interface ReceiverConnectionEntry {
  receiver_id: string;
  source_type: string;
  source_label: string;
  endpoint: string | null;
  connection: ConnectionStatusInfo;
}

/** One link-server client in GET /api/connections (slice-107). */
export interface LinkClientSnapshot {
  name: string;
  control: boolean;
  streaming: boolean;
  connected_s: number;
  dropped_samples: number;
  dropped_events: number;
  sent_bytes: number;
  queued_frames: number;
}

export interface SpyClientSnapshot {
  name: string;
  control: boolean;
  streaming: boolean;
  iq_format: number;
  decimation: number;
  sent_frames: number;
}

export interface LinkPeerInfo {
  name: string;
  hostname: string;
  link_port: number;
  spyserver_port: number;
  sample_rate: number;
  center_freq: number;
  link_clients: number;
  spyserver_clients: number;
}

export interface LinkDiscoverResponse {
  reachable: boolean;
  host: string;
  port: number;
  peer: LinkPeerInfo | null;
}

export interface ConnectionsResponse {
  receivers: ReceiverConnectionEntry[];
  link: {
    enabled: boolean;
    port: number;
    discovery_port?: number;
    clients: LinkClientSnapshot[];
  };
  spyserver?: { enabled: boolean; port: number; clients: SpyClientSnapshot[] };
}

/** Body for POST /api/receivers. Mirrors the server's CreateReceiverRequest. */
export interface SpawnReceiverRequest {
  center_freq?: number;
  sample_rate?: number;
  mode?: string;
  source_type?: string;
  source_kwargs?: Record<string, unknown>;
}

export interface SavedRemote {
  id: string;
  label: string;
  source_type: string;
  endpoint: string;
  source_kwargs: Record<string, unknown>;
  center_freq: number | null;
  mode: string | null;
  sample_rate: number | null;
  last_used: number;
}

export interface SpawnReceiverResponse {
  receiver_id: string;
  center_freq: number;
  sample_rate: number;
  mode: string;
}

// ---- User settings + Debug log types (slice-5.1) ---------------------------

export interface DisplaySettings {
  theme: 'dark' | 'light' | 'system';
  waterfall_colormap: 'radio' | 'viridis' | 'turbo' | 'jet' | 'grayscale';
  spectrum_show_peak_hold: boolean;
  spectrum_averaging: 'none' | 'linear' | 'exponential';
  spectrum_decay_alpha: number;
  freq_display_unit: 'hz' | 'khz' | 'mhz';
  show_passband_overlay: boolean;
  speak_announcements: boolean;
  scope3d_style: 'fall' | 'tail' | 'classic';
}

export interface StationCheckItem {
  id: string;
  label: string;
  status: 'ok' | 'warn' | 'fail' | 'info';
  detail: string;
  hint: string;
}

export interface StationCheckResponse {
  checks: StationCheckItem[];
  generated_at: string;
}

export interface AudioSettings {
  master_volume: number;
  connection_profile: 'lan' | 'internet' | 'lowbandwidth';
  preferred_output_device: string;
  default_squelch_db: number;
  force_mono: boolean;
}

export interface DSPUserSettings {
  default_dsp_mode: 'raw' | 'classic';
  default_agc_enabled: boolean;
  default_low_cut_hz: number | null;
  default_high_cut_hz: number | null;
  default_notch_enabled: boolean;
  default_notch_freq_hz: number;
  default_notch_q: number;
  default_noise_blanker_enabled: boolean;
  default_noise_blanker_threshold: number;
}

export interface SourcesSettings {
  default_source_type: string;
  default_sample_rate: number;
  default_center_freq: number;
}

export interface DecoderSettings {
  auto_attach_adsb: boolean;
  auto_attach_ais: boolean;
  auto_attach_dump978: boolean;
}

export interface DebugSettings {
  log_capture_enabled: boolean;
  log_ring_capacity: number;
  error_ring_capacity: number;
  capture_async_exceptions: boolean;
  capture_unhandled_exceptions: boolean;
}

export interface UserSettings {
  display: DisplaySettings;
  audio: AudioSettings;
  dsp: DSPUserSettings;
  sources: SourcesSettings;
  decoders: DecoderSettings;
  debug: DebugSettings;
}

export interface LogEntry {
  timestamp: string;
  level: string;
  logger: string;
  message: string;
  fields: Record<string, unknown>;
}

export interface DebugLogStats {
  counts_by_level: Record<string, number>;
  total_captured: number;
  total_dropped: number;
  all_capacity: number;
  errors_capacity: number;
  all_current: number;
  errors_current: number;
}

export interface DebugLogResponse {
  entries: LogEntry[];
  count: number;
  stats: DebugLogStats;
  filters?: {
    level?: string;
    logger?: string;
    message?: string;
    limit: number;
    offset: number;
  };
}

// ---- Per-receiver DSP params (slice-5.2) ------------------------------------
// Mirrors the backend DSPParams dataclass in apps/server/openwebrx_plus/dsp/types.py.
// All fields optional — null = "use the mode default" for that field.

export interface DSPParams {
  low_cut_hz: number | null;
  high_cut_hz: number | null;
  agc_enabled: boolean | null;
  squelch_db: number | null;
  dc_block_enabled: boolean | null;
  deemphasis_enabled: boolean | null;
  manual_gain_db: number | null;
  // Slice-5.3 — not yet implemented in the chain (accepted but no-op).
  notch_enabled: boolean | null;
  notch_freq_hz: number | null;
  notch_q: number | null;
  noise_blanker_enabled: boolean | null;
  noise_blanker_threshold: number | null;
}

// ---- Client ----------------------------------------------------------------

/** Normalized REST failure — carries the server's detail message when present. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(`API ${status}: ${detail}`);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (body && typeof body.detail === 'string') detail = body.detail;
    } catch {
      /* non-JSON error body — keep statusText */
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  listSources: () => request<SourceManifest[]>('/api/sources'),

  listHardware: () => request<HardwareDevice[]>('/api/hardware'),

  /** Baked IQ fixtures — one-click replay targets for the file source. */
  listFixtures: () => request<IqFixture[]>('/api/fixtures'),

  /** Available decoder plugins (ADR-003). */
  listDecoders: () => request<DecoderManifest[]>('/api/decoders'),

  /** Decoders currently attached to a receiver. */
  listReceiverDecoders: (receiverId: string) =>
    request<DecoderStatus[]>(`/api/receivers/${encodeURIComponent(receiverId)}/decoders`),

  /** Attach a decoder to a running receiver (409 if already attached). */
  attachDecoder: (receiverId: string, name: string) =>
    request<{ name: string; attached: boolean }>(
      `/api/receivers/${encodeURIComponent(receiverId)}/decoders`,
      { method: 'POST', body: JSON.stringify({ name }) },
    ),

  /** Detach a decoder from a receiver. */
  /** IQ recording start/stop for a receiver (slice-150 panel Record). */
  startRecording: (receiverId: string) =>
    request<unknown>(`/api/recordings/${receiverId}`, { method: 'POST' }),
  stopRecording: (receiverId: string) =>
    request<unknown>(`/api/recordings/${receiverId}`, { method: 'DELETE' }),

  detachDecoder: (receiverId: string, name: string) =>
    request<void>(
      `/api/receivers/${encodeURIComponent(receiverId)}/decoders/${encodeURIComponent(name)}`,
      { method: 'DELETE' },
    ),

  /** Fetch a remote receiver directory. 503 (offline + no cache) throws. */
  fetchDirectory: (provider: 'kiwi' | 'receiverbook', refresh = false) =>
    request<DirectoryResponse>(
      `/api/directory/${provider}${refresh ? '?refresh=1' : ''}`,
    ),

  listReceivers: () => request<ReceiverInfo[]>('/api/receivers'),

  /** Connection health snapshot: receivers + link clients (slice-107). */
  getConnections: () => request<ConnectionsResponse>('/api/connections'),

  /** Server-side station checklist (slice-136, sdroxide borrow). */
  stationCheck: () => request<StationCheckResponse>('/api/debug/station-check'),

  /** Classify a receiver homepage as kiwi | openwebrx | unknown (slice-99). */
  probeReceiver: (url: string) =>
    request<{ kind: string; title: string; final_url: string; error?: string }>(
      `/api/sources/probe?url=${encodeURIComponent(url)}`,
    ),

  /** UDP-probe an OWRX-Link peer (slice-111/112): summary or reachable=false. */
  discoverLinkPeer: (host: string, port?: number) =>
    request<LinkDiscoverResponse>(
      `/api/link/discover?host=${encodeURIComponent(host)}${
        port ? `&port=${port}` : ''
      }`,
    ),

  spawnReceiver: (req: SpawnReceiverRequest) =>
    request<SpawnReceiverResponse>('/api/receivers', {
      method: 'POST',
      body: JSON.stringify(req),
    }),

  /** Saved remote receivers (slice-155; persisted server-side). */
  listRemotes: () =>
    request<{ remotes: SavedRemote[] }>('/api/remotes'),
  saveRemote: (r: Omit<SavedRemote, 'id' | 'last_used'>) =>
    request<SavedRemote>('/api/remotes', {
      method: 'POST',
      body: JSON.stringify(r),
    }),
  deleteRemote: (id: string) =>
    request<void>(`/api/remotes/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  destroyReceiver: (receiverId: string) =>
    request<void>(`/api/receivers/${encodeURIComponent(receiverId)}`, {
      method: 'DELETE',
    }),

  // ---- Settings + Debugger (slice-5.1) ------------------------------------

  /** Get the current user settings (with persistence to TOML on the server). */
  getUserSettings: () => request<UserSettings>('/api/settings'),

  /** Partial-update user settings. Only sections present in the patch are
   *  mutated. Unknown sections/fields are ignored server-side. */
  updateUserSettings: (patch: Partial<UserSettings>) =>
    request<UserSettings>('/api/settings', {
      method: 'PUT',
      body: JSON.stringify(patch),
    }),

  /** Reset user settings to defaults. */
  resetUserSettings: () =>
    request<UserSettings>('/api/settings/reset', { method: 'POST' }),

  /** Recent log entries (newest-first). Filter by level/logger/message substrings. */
  getDebugLogs: (params: {
    level?: string;
    logger?: string;
    message?: string;
    limit?: number;
    offset?: number;
  } = {}) => {
    const qs = new URLSearchParams();
    if (params.level) qs.set('level', params.level);
    if (params.logger) qs.set('logger', params.logger);
    if (params.message) qs.set('message', params.message);
    if (params.limit) qs.set('limit', String(params.limit));
    if (params.offset) qs.set('offset', String(params.offset));
    const query = qs.toString();
    return request<DebugLogResponse>(
      `/api/debug/logs${query ? `?${query}` : ''}`,
    );
  },

  /** Recent warnings+errors (newest-first). */
  getDebugErrors: (limit = 100, offset = 0) =>
    request<DebugLogResponse>(
      `/api/debug/errors?limit=${limit}&offset=${offset}`,
    ),

  /** Counts by level + buffer capacities. */
  getDebugStats: () => request<DebugLogStats>('/api/debug/stats'),

  /** Drop all entries from the ring buffer. */
  clearDebugLogs: () =>
    request<{ status: string }>('/api/debug/clear', { method: 'POST' }),

  /** Export all entries as newline-delimited JSON. Returns a Blob so the
   *  caller can trigger a download. */
  exportDebugLogs: async (): Promise<Blob> => {
    const res = await fetch('/api/debug/export');
    if (!res.ok) {
      throw new ApiError(res.status, res.statusText);
    }
    return res.blob();
  },
};

// ---- Deep-link parsing (client side of ADR-006) ----------------------------

export interface ParsedRemoteUrl {
  /** 'openwebrx_remote' | 'kiwi' — which source plugin to spawn. */
  sourceType: 'openwebrx_remote' | 'kiwi';
  /** source_kwargs for POST /api/receivers. */
  sourceKwargs: Record<string, unknown>;
  /** Tuned frequency from the #freq= hash, if present. */
  freqHz: number | null;
  /** Modulation from #mod=, if present (server normalizes). */
  mod: string | null;
}

/**
 * Parse a pasted remote-receiver URL into spawn parameters.
 *
 * OpenWebRX(+) deep links look like:
 *   http://boomerthedog.com:8073/#freq=3570000,mod=lsb,sql=-150
 * KiwiSDR URLs look like:
 *   http://rx.example.kiwisdr.com:8073/  (no deep-link hash convention)
 *
 * We can't distinguish the two by URL shape alone (both default to :8073),
 * so the caller passes an explicit type guess; the quick-connect box exposes
 * both buttons and defaults to openwebrx_remote (the more common case and
 * the one with deep-link support).
 */
export function parseRemoteUrl(
  raw: string,
  sourceType: 'openwebrx_remote' | 'kiwi' = 'openwebrx_remote',
): ParsedRemoteUrl | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;

  // Accept bare host[:port] too — normalize to a parseable URL.
  const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed)
    ? trimmed
    : `http://${trimmed}`;

  let url: URL;
  try {
    url = new URL(withScheme);
  } catch {
    return null;
  }
  if (!url.hostname) return null;

  // Slice the "#a=1,b=2" hash into a key/value map (OpenWebRX format).
  const hashParams = new Map<string, string>();
  if (url.hash.startsWith('#') && url.hash.length > 1) {
    for (const part of url.hash.slice(1).split(',')) {
      const eq = part.indexOf('=');
      if (eq > 0) hashParams.set(part.slice(0, eq), part.slice(eq + 1));
    }
  }

  const port = url.port ? Number(url.port) : url.protocol === 'https:' ? 443 : 80;

  if (sourceType === 'kiwi') {
    // KiwiSdrSource takes host/port (no deep-link hash convention).
    return {
      sourceType,
      sourceKwargs: { host: url.hostname, port: port === 80 ? 8073 : port },
      freqHz: null,
      mod: null,
    };
  }

  // openwebrx_remote accepts the full deep-link URL verbatim — the server's
  // parse_openwebrx_url() extracts host/port/freq/mod/sql itself. Passing the
  // whole URL keeps boomerthedog-style links working end to end.
  const freqRaw = hashParams.get('freq');
  const freqHz = freqRaw !== undefined && /^\d+(\.\d+)?$/.test(freqRaw) ? Math.round(Number(freqRaw)) : null;
  return {
    sourceType,
    sourceKwargs: { url: trimmed },
    freqHz,
    mod: hashParams.get('mod') ?? null,
  };
}

/** Canonical host:port for a parsed remote URL (slice-103 duplicate guard).
 *  Kiwi/OpenWebRX servers allow one connection per IP (Kiwi badp=5), so
 *  spawning a second receiver to the same endpoint kicks the first. */
export function remoteEndpointOf(p: ParsedRemoteUrl): string {
  if (p.sourceType === 'kiwi') {
    return `${String(p.sourceKwargs.host ?? '').toLowerCase()}:${String(p.sourceKwargs.port ?? '')}`;
  }
  try {
    const u = new URL(String(p.sourceKwargs.url ?? ''));
    const port = u.port || (u.protocol === 'https:' ? '443' : '80');
    return `${u.hostname.toLowerCase()}:${port}`;
  } catch {
    return '';
  }
}

/** Find an existing receiver already connected to the same endpoint+type. */
export function findDuplicateReceiver(
  list: ReceiverInfo[],
  p: ParsedRemoteUrl,
): ReceiverInfo | null {
  const target = remoteEndpointOf(p);
  if (!target || target === ':') return null;
  return (
    list.find(
      (r) =>
        r.source?.type === p.sourceType &&
        (r.source?.endpoint ?? '').toLowerCase() === target,
    ) ?? null
  );
}

// ---- Formatting helpers (shared by pickers/browser) ------------------------

export function formatHz(hz: number): string {
  if (hz >= 1e9) return `${(hz / 1e9).toFixed(3)} GHz`;
  if (hz >= 1e6) return `${(hz / 1e6).toFixed(4)} MHz`;
  if (hz >= 1e3) return `${(hz / 1e3).toFixed(1)} kHz`;
  return `${hz} Hz`;
}
