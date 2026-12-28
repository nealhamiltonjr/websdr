/** DebugPanel — the in-app Debugger modal (slice-5.1).
 *
 *  Two views:
 *    Logs    — every captured log event, filterable by level / logger /
 *              message substrings, paginated, with stats + export.
 *    Errors  — just warnings and above (a focused red-triangle list).
 *
 *  Polls GET /api/debug/logs (or /api/debug/errors) at a slow rate while
 *  open. The user can manually refresh or set auto-refresh (5s default).
 *  POST /api/debug/clear wipes the ring buffer; GET /api/debug/export
 *  downloads an NDJSON dump.
 *
 *  The level / logger / message filters compose — only events matching
 *  all three substrings are returned. Pagination is via offset+limit
 *  query params on the same endpoint.
 */

import {
  createEffect,
  createSignal,
  For,
  Show,
  type JSX,
  onCleanup,
} from 'solid-js';
import {
  api,
  type ConnectionsResponse,
  type LogEntry,
  type DebugLogStats,
} from '../lib/api';
import { connectionDetail, connectionDotClass, connectionLabel } from '../lib/connectionStatus';
import { formatLogTime } from '../lib/debugBeacon';

export interface DebugPanelProps {
  onClose: () => void;
}

type View = 'logs' | 'errors';

const LEVEL_COLORS: Record<string, string> = {
  debug: 'text-slate-400',
  info: 'text-sky-400',
  warning: 'text-amber-400',
  error: 'text-red-400',
  critical: 'text-red-500 font-bold',
};

const LEVELS = ['debug', 'info', 'warning', 'error', 'critical'] as const;
const PAGE_SIZE = 50;

export function DebugPanel(props: DebugPanelProps): JSX.Element {
  const [view, setView] = createSignal<View>('logs');
  const [level, setLevel] = createSignal<string>('');
  const [logger, setLogger] = createSignal<string>('');
  const [message, setMessage] = createSignal<string>('');
  const [offset, setOffset] = createSignal(0);
  const [entries, setEntries] = createSignal<LogEntry[]>([]);
  const [stats, setStats] = createSignal<DebugLogStats | null>(null);
  const [error, setError] = createSignal<string | null>(null);
  const [autoRefresh, setAutoRefresh] = createSignal(true);
  const [loading, setLoading] = createSignal(false);
  // Slice-107: connection health snapshot (refreshed with the logs poll).
  const [connections, setConnections] = createSignal<ConnectionsResponse | null>(null);
  // Slice-101: fullscreen toggle + click-to-expand row detail.
  const [fullscreen, setFullscreen] = createSignal(false);
  const [expanded, setExpanded] = createSignal<number | null>(null);

  async function refresh() {
    setLoading(true);
    setError(null);
    try {
      const levelParam = view() === 'logs' && level() ? level() : undefined;
      const loggerParam = view() === 'logs' && logger() ? logger() : undefined;
      const messageParam =
        view() === 'logs' && message() ? message() : undefined;
      if (view() === 'logs') {
        const resp = await api.getDebugLogs({
          level: levelParam,
          logger: loggerParam,
          message: messageParam,
          limit: PAGE_SIZE,
          offset: offset(),
        });
        setEntries(resp.entries);
        setStats(resp.stats);
        setExpanded(null);
      } else {
        const resp = await api.getDebugErrors(PAGE_SIZE, offset());
        setEntries(resp.entries);
        setStats(resp.stats);
        setExpanded(null);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Refresh failed');
    } finally {
      setLoading(false);
    }
    try {
      setConnections(await api.getConnections());
    } catch {
      /* connections strip is best-effort */
    }
  }

  // Initial fetch + auto-refresh poll.
  createEffect(() => {
    // Re-fetch when view / filters / offset change.
    refresh();
  });

  let timer: ReturnType<typeof setInterval> | null = null;
  createEffect(() => {
    if (timer) clearInterval(timer);
    if (autoRefresh()) {
      timer = setInterval(refresh, 5000);
    }
  });

  onCleanup(() => {
    if (timer) clearInterval(timer);
  });

  async function handleClear() {
    if (!confirm('Clear all captured log entries?')) return;
    try {
      setError(null);
      await api.clearDebugLogs();
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Clear failed');
    }
  }

  async function handleExport() {
    try {
      setError(null);
      const blob = await api.exportDebugLogs();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `openwebrx-plus-logs-${new Date()
        .toISOString()
        .replace(/[:.]/g, '-')}.ndjson`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Export failed');
    }
  }

  function handleFilterReset() {
    setLevel('');
    setLogger('');
    setMessage('');
    setOffset(0);
  }

  const s = () => stats();

  return (
    <div class="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm">
      <div
        class={`flex flex-col border border-slate-700 bg-slate-900 shadow-2xl ${
          fullscreen()
            ? 'h-[100dvh] w-full max-w-none rounded-none'
            : 'h-[92vh] w-full max-w-6xl rounded-lg'
        }`}
      >
        {/* Header */}
        <div class="flex items-center justify-between border-b border-slate-700 px-6 py-3">
          <h2 class="text-lg font-semibold text-slate-100">Debugger</h2>
          <div class="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setAutoRefresh(!autoRefresh())}
              class="rounded border border-slate-600 px-2 py-1 text-xs text-slate-300 hover:bg-slate-700"
            >
              Auto-refresh: {autoRefresh() ? 'ON' : 'OFF'}
            </button>
            <button
              type="button"
              onClick={refresh}
              disabled={loading()}
              class="rounded border border-slate-600 px-2 py-1 text-xs text-slate-300 hover:bg-slate-700 disabled:opacity-50"
            >
              {loading() ? 'Refreshing…' : 'Refresh'}
            </button>
            <button
              type="button"
              onClick={handleExport}
              class="rounded border border-slate-600 px-2 py-1 text-xs text-slate-300 hover:bg-slate-700"
            >
              Export NDJSON
            </button>
            <button
              type="button"
              onClick={() => setFullscreen(!fullscreen())}
              class="rounded border border-slate-600 px-2 py-1 text-xs text-slate-300 hover:bg-slate-700"
              title={fullscreen() ? 'Shrink debugger' : 'Expand debugger to full screen'}
            >
              {fullscreen() ? 'Shrink' : 'Expand'}
            </button>
            <button
              type="button"
              onClick={handleClear}
              class="rounded border border-red-700 px-2 py-1 text-xs text-red-300 hover:bg-red-900"
            >
              Clear
            </button>
            <button
              type="button"
              onClick={props.onClose}
              class="rounded px-2 py-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
              aria-label="Close debugger"
            >
              ✕
            </button>
          </div>
        </div>

        {/* Stats bar */}
        <div class="flex flex-wrap gap-3 border-b border-slate-800 bg-slate-950/40 px-6 py-2 text-xs text-slate-400">
          <Show when={s()}>
            {(stats) => (
              <>
                <span>
                  captured: <span class="text-slate-200">{stats().total_captured}</span>
                </span>
                <span>
                  dropped: <span class="text-slate-200">{stats().total_dropped}</span>
                </span>
                <span>
                  buffer: <span class="text-slate-200">{stats().all_current}</span> /{' '}
                  {stats().all_capacity}
                </span>
                <span>
                  errors: <span class="text-slate-200">{stats().errors_current}</span> /{' '}
                  {stats().errors_capacity}
                </span>
                <span>·</span>
                <For each={LEVELS}>
                  {(lv) => (
                    <span>
                      {lv}:{' '}
                      <span class="text-slate-200">
                        {stats().counts_by_level[lv] ?? 0}
                      </span>
                    </span>
                  )}
                </For>
              </>
            )}
          </Show>
        </div>

        {/* Connections health (slice-107) */}
        <Show when={connections()}>
          {(conns) => (
            <div class="border-b border-slate-800 bg-slate-950/40 px-6 py-2 text-xs">
              <div class="mb-1 font-semibold uppercase tracking-wide text-slate-400">
                Connections
              </div>
              <div class="flex flex-col gap-1">
                <For each={conns().receivers}>
                  {(r) => (
                    <div class="flex flex-wrap items-center gap-x-3 gap-y-0.5">
                      <span
                        class={`inline-block h-2 w-2 shrink-0 rounded-full ${connectionDotClass(r.connection.state)}`}
                        title={r.connection.error ?? r.connection.state}
                      />
                      <span class="text-slate-200">{r.receiver_id}</span>
                      <span class="text-slate-400">
                        {r.source_label}
                        <Show when={r.endpoint}>{` · ${r.endpoint}`}</Show>
                      </span>
                      <span class="text-slate-300">{connectionLabel(r.connection.state)}</span>
                      <span class="text-slate-500">
                        fft {r.connection.fft_frames} · audio {r.connection.audio_frames}
                      </span>
                      <Show when={connectionDetail(r.connection)}>
                        <span
                          class="max-w-[420px] truncate text-amber-450"
                          title={connectionDetail(r.connection)}
                        >
                          {connectionDetail(r.connection)}
                        </span>
                      </Show>
                    </div>
                  )}
                </For>
                <Show when={conns().spyserver?.enabled}>
                  <div class="mt-1 text-slate-400">
                    SpyServer listener :{conns().spyserver!.port} —{' '}
                    {conns().spyserver!.clients.length} client(s)
                    <For each={conns().spyserver!.clients}>
                      {(c) => (
                        <span class="ml-2 text-slate-300">
                          {c.name}
                          {c.control ? ' (control)' : ''} · {c.streaming ? 'streaming' : 'idle'} ·
                          fmt{c.iq_format} decim{c.decimation}
                        </span>
                      )}
                    </For>
                  </div>
                </Show>
                <Show when={conns().link.enabled}>
                  <div class="mt-1 text-slate-400">
                    Link server :{conns().link.port}
                    {conns().link.discovery_port
                      ? ` · discovery UDP :${conns().link.discovery_port}`
                      : ''}{' '}
                    — {conns().link.clients.length} client(s)
                    <For each={conns().link.clients}>
                      {(c) => (
                        <span class="ml-2 text-slate-300">
                          {c.name}
                          {c.control ? ' (control)' : ''} · {c.streaming ? 'streaming' : 'idle'} ·
                          sent {(c.sent_bytes / 1048576).toFixed(1)} MB · dropped{' '}
                          {c.dropped_samples}
                        </span>
                      )}
                    </For>
                  </div>
                </Show>
              </div>
            </div>
          )}
        </Show>

        {/* View switch + filters */}
        <div class="flex flex-wrap items-center gap-2 border-b border-slate-800 px-6 py-2">
          <div class="flex rounded border border-slate-700">
            <button
              type="button"
              onClick={() => {
                setView('logs');
                setOffset(0);
              }}
              class={`px-3 py-1 text-xs ${
                view() === 'logs'
                  ? 'bg-slate-700 text-slate-100'
                  : 'text-slate-400 hover:bg-slate-800'
              }`}
            >
              Logs
            </button>
            <button
              type="button"
              onClick={() => {
                setView('errors');
                setOffset(0);
              }}
              class={`px-3 py-1 text-xs ${
                view() === 'errors'
                  ? 'bg-slate-700 text-slate-100'
                  : 'text-slate-400 hover:bg-slate-800'
              }`}
            >
              Errors only
            </button>
          </div>
          <Show when={view() === 'logs'}>
            <select
              class="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-100"
              value={level()}
              onChange={(e) => {
                setLevel(e.currentTarget.value);
                setOffset(0);
              }}
            >
              <option value="">All levels</option>
              <For each={LEVELS}>{(lv) => <option value={lv}>{lv}</option>}</For>
            </select>
            <input
              type="text"
              class="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-100"
              placeholder="logger substring"
              value={logger()}
              onInput={(e) => {
                setLogger(e.currentTarget.value);
                setOffset(0);
              }}
            />
            <input
              type="text"
              class="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-100"
              placeholder="message substring"
              value={message()}
              onInput={(e) => {
                setMessage(e.currentTarget.value);
                setOffset(0);
              }}
            />
            <button
              type="button"
              onClick={handleFilterReset}
              class="rounded border border-slate-600 px-2 py-1 text-xs text-slate-300 hover:bg-slate-700"
            >
              Clear filters
            </button>
          </Show>
          <div class="ml-auto flex gap-2">
            <button
              type="button"
              onClick={() => setOffset(Math.max(0, offset() - PAGE_SIZE))}
              disabled={offset() === 0}
              class="rounded border border-slate-600 px-2 py-1 text-xs text-slate-300 hover:bg-slate-700 disabled:opacity-30"
            >
              ← Prev
            </button>
            <span class="text-xs text-slate-400">
              offset {offset()}–{offset() + entries().length}
            </span>
            <button
              type="button"
              onClick={() => setOffset(offset() + PAGE_SIZE)}
              disabled={entries().length < PAGE_SIZE}
              class="rounded border border-slate-600 px-2 py-1 text-xs text-slate-300 hover:bg-slate-700 disabled:opacity-30"
            >
              Next →
            </button>
          </div>
        </div>

        {/* Error banner */}
        <Show when={error()}>
          <div class="border-b border-red-900 bg-red-950/50 px-6 py-2 text-xs text-red-300">
            Error: {error()}
          </div>
        </Show>

        {/* Entry list */}
        <div class="flex-1 overflow-y-auto bg-slate-950 font-mono text-xs">
          <Show
            when={entries().length > 0}
            fallback={
              <div class="flex h-full items-center justify-center text-slate-500">
                No entries match the current filters.
              </div>
            }
          >
            <table class="w-full table-fixed border-collapse">
              <colgroup>
                <col style={{ width: '118px' }} />
                <col style={{ width: '76px' }} />
                <col style={{ width: '230px' }} />
                <col />
              </colgroup>
              <thead class="sticky top-0 bg-slate-900 text-slate-400">
                <tr>
                  <th class="border-b border-slate-800 px-2 py-1 text-left">
                    Time
                  </th>
                  <th class="border-b border-slate-800 px-2 py-1 text-left">
                    Level
                  </th>
                  <th class="border-b border-slate-800 px-2 py-1 text-left">
                    Logger
                  </th>
                  <th class="border-b border-slate-800 px-2 py-1 text-left">
                    Message (click a row to expand)
                  </th>
                </tr>
              </thead>
              <tbody>
                <For each={entries()}>
                  {(entry, idx) => (
                    <>
                      <tr
                        class="cursor-pointer hover:bg-slate-900"
                        onClick={() =>
                          setExpanded(expanded() === idx() ? null : idx())
                        }
                        title="Click to expand full message"
                      >
                        <td
                          class="border-b border-slate-900 px-2 py-1 text-slate-500"
                          title={entry.timestamp}
                        >
                          {formatLogTime(entry.timestamp)}
                        </td>
                        <td
                          class={`border-b border-slate-900 px-2 py-1 ${
                            LEVEL_COLORS[entry.level] ?? 'text-slate-300'
                          }`}
                        >
                          {entry.level}
                        </td>
                        <td class="break-all border-b border-slate-900 px-2 py-1 text-slate-400">
                          {entry.logger}
                        </td>
                        <td class="whitespace-pre-wrap break-words border-b border-slate-900 px-2 py-1 text-slate-200">
                          {entry.message}
                          <Show when={Object.keys(entry.fields).length > 0}>
                            <span class="ml-2 break-all text-slate-500">
                              {JSON.stringify(entry.fields)}
                            </span>
                          </Show>
                        </td>
                      </tr>
                      <Show when={expanded() === idx()}>
                        <tr>
                          <td
                            colspan={4}
                            class="border-b border-slate-800 bg-slate-900/70 px-3 py-2"
                          >
                            <div class="mb-1 text-[10px] uppercase tracking-wide text-slate-500">
                              {entry.timestamp} · {entry.logger} · {entry.level}
                            </div>
                            <pre class="whitespace-pre-wrap break-all text-slate-100">
                              {entry.message}
                            </pre>
                            <Show when={Object.keys(entry.fields).length > 0}>
                              <pre class="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-all text-slate-400">
                                {JSON.stringify(entry.fields, null, 2)}
                              </pre>
                            </Show>
                          </td>
                        </tr>
                      </Show>
                    </>
                  )}
                </For>
              </tbody>
            </table>
          </Show>
        </div>
      </div>
    </div>
  );
}
