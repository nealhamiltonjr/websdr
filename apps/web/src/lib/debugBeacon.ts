/** Flight-recorder client beacon.
 *
 *  Batches browser-originated debug events (JS errors, unhandled
 *  rejections, console.error/warn) and POSTs them to
 *  POST /api/debug/client-events, where they land in the same ring buffer
 *  as server logs (logger = `client.<component>`). This is what lets a
 *  developer/agent diagnose a black screen or worker failure from the
 *  server's debug API instead of asking the user for screenshots.
 *
 *  Fire-and-forget by design: every path is guarded so the beacon itself
 *  can never throw into the app, and console capture has a re-entry flag
 *  so reporting cannot recurse.
 */

export interface ClientDebugEvent {
  level: 'debug' | 'info' | 'warning' | 'error';
  component: string;
  message: string;
  fields?: Record<string, unknown>;
}

const ENDPOINT = '/api/debug/client-events';
const MAX_QUEUE = 200;
const FLUSH_EVERY_MS = 3000;

let queue: ClientDebugEvent[] = [];
let installed = false;
let reporting = false;
let timer: ReturnType<typeof setInterval> | undefined;

function stringifyArg(arg: unknown): string {
  if (arg instanceof Error) return `${arg.name}: ${arg.message}`;
  if (typeof arg === 'string') return arg;
  try {
    return String(arg);
  } catch {
    return '[unprintable]';
  }
}

export function reportClientEvent(
  level: ClientDebugEvent['level'],
  component: string,
  message: string,
  fields?: Record<string, unknown>,
): void {
  // Never throw into the app from the beacon.
  try {
    if (queue.length >= MAX_QUEUE) queue.shift();
    queue.push({ level, component, message: message.slice(0, 2000), fields });
    if (queue.length >= 20) flushClientDebug();
  } catch {
    // ignore
  }
}

export function flushClientDebug(): void {
  if (queue.length === 0) return;
  const batch = queue;
  queue = [];
  try {
    void fetch(ENDPOINT, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ events: batch }),
      keepalive: true,
    }).catch(() => undefined);
  } catch {
    // ignore — fetch itself threw synchronously (e.g. no network stack)
  }
}

export function installDebugBeacon(): void {
  if (installed || typeof window === 'undefined') return;
  installed = true;

  window.addEventListener('error', (ev) => {
    reportClientEvent('error', 'window', ev.message || 'window error', {
      filename: ev.filename ?? '',
      lineno: ev.lineno ?? 0,
      colno: ev.colno ?? 0,
    });
    flushClientDebug();
  });

  window.addEventListener('unhandledrejection', (ev) => {
    reportClientEvent('error', 'promise', stringifyArg(ev.reason), {
      stack: ev.reason instanceof Error ? (ev.reason.stack ?? '') : '',
    });
    flushClientDebug();
  });

  const origError = console.error.bind(console);
  const origWarn = console.warn.bind(console);
  console.error = (...args: unknown[]) => {
    origError(...args);
    if (!reporting) {
      reporting = true;
      try {
        reportClientEvent('error', 'console', args.map(stringifyArg).join(' ').slice(0, 2000));
      } finally {
        reporting = false;
      }
    }
  };
  console.warn = (...args: unknown[]) => {
    origWarn(...args);
    if (!reporting) {
      reporting = true;
      try {
        reportClientEvent('warning', 'console', args.map(stringifyArg).join(' ').slice(0, 2000));
      } finally {
        reporting = false;
      }
    }
  };

  timer = setInterval(flushClientDebug, FLUSH_EVERY_MS);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushClientDebug();
  });
  window.addEventListener('pagehide', flushClientDebug);
}

/** Compact local timestamp for log tables (slice-101): "HH:MM:SS.mmm".
 *  Falls back to the raw ISO string when unparseable. */
export function formatLogTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number, w = 2) => String(n).padStart(w, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
}

/** Test helper: drop queued events and uninstall interval state. */
export function resetDebugBeaconCache(): void {
  queue = [];
  reporting = false;
  if (timer !== undefined) {
    clearInterval(timer);
    timer = undefined;
  }
}
