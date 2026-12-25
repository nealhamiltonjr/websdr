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
      return 'Stale — no frames recently';
    case 'error':
      return 'Connection error';
    default:
      return 'Idle';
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
