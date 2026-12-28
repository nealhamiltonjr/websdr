/** Connection-status presentation helpers (slice-99).
 *
 *  Maps the server-reported connection state (GET /api/receivers →
 *  connection.state) to a dot colour + label for the TuningBar and
 *  receiver tabs. The server is the source of truth (it knows when
 *  frames last flowed and whether the stream died); the UI never
 *  guesses from silence.
 */

export type ConnectionDot = 'live' | 'stale' | 'error' | 'idle';

export function connectionDot(state: string | null | undefined): ConnectionDot {
  switch (state) {
    case 'streaming':
      return 'live';
    case 'stale':
      return 'stale';
    case 'error':
      return 'error';
    default:
      return 'idle';
  }
}

export function connectionLabel(state: string | null | undefined): string {
  switch (connectionDot(state)) {
    case 'live':
      return 'Live';
    case 'stale':
      return 'Stale';
    case 'error':
      return 'Connection error';
    default:
      return 'Idle';
  }
}

export interface ConnectionLike {
  state?: string | null;
  detail?: string | null;
  error?: string | null;
  last_error?: string | null;
  reconnect?: { attempt: number; next_in_s: number } | null;
}

/** Slice-161: the "exactly what's going on" line for a connection —
 *  server detail first, then error/last_error, then legacy text. */
export function connectionDetail(conn: ConnectionLike | null | undefined): string {
  if (!conn) return '';
  const base = conn.detail?.trim() || conn.error?.trim() || conn.last_error?.trim() || '';
  const retry = conn.reconnect
    ? `Reconnecting — attempt ${conn.reconnect.attempt} in ${Math.ceil(conn.reconnect.next_in_s)}s`
    : '';
  if (base && retry) return `${base} · ${retry}`;
  if (retry) return retry;
  if (base) return base;
  switch (connectionDot(conn.state)) {
    case 'stale':
      return 'No frames recently — source may have stalled';
    case 'error':
      return 'Stream ended with an error (see Debug panel logs)';
    case 'live':
      return '';
    default:
      return 'Not started';
  }
}

/** Tailwind classes for the status dot (matches the base-800 palette). */
export function connectionDotClass(state: string | null | undefined): string {
  switch (connectionDot(state)) {
    case 'live':
      return 'bg-emerald-400';
    case 'stale':
      return 'bg-amber-450';
    case 'error':
      return 'bg-rose-500';
    default:
      return 'bg-base-500';
  }
}
