/** AiTeacherPanel — LLM teacher loop UI (slice-90).
 *
 *  Settings "AI Teacher" section: shows provider status, submits
 *  text + context for review, and displays the teacher's verdict.
 *  Every exchange is recorded server-side into the labeled-example
 *  dataset (the local student model's future training corpus).
 *  When the teacher isn't configured the panel says exactly which
 *  settings are missing instead of failing obscurely.
 */

import { createSignal, onMount, Show, type JSX } from 'solid-js';

interface TeacherStatus {
  enabled: boolean;
  configured: boolean;
  base_url: string;
  model: string;
  api_key_configured: boolean;
  dataset_path: string;
  examples: number;
  dataset?: {
    examples: number;
    by_decoder: Record<string, number>;
    by_mode: Record<string, number>;
    avg_latency_ms: number | null;
  };
}

interface TeacherResult {
  teacher_text: string;
  model: string;
  latency_ms: number;
  example_id: string;
  recorded: boolean;
}

const inputCls = 'rounded bg-base-800 px-2 py-1 text-sm text-base-100';
const labelCls = 'flex flex-col gap-1 text-[11px] uppercase tracking-wide text-base-400';

export function AiTeacherPanel(): JSX.Element {
  const [status, setStatus] = createSignal<TeacherStatus | null>(null);
  const [text, setText] = createSignal('');
  const [instruction, setInstruction] = createSignal('');
  const [receiverId, setReceiverId] = createSignal('');
  const [mode, setMode] = createSignal('');
  const [freqHz, setFreqHz] = createSignal('');
  const [result, setResult] = createSignal<TeacherResult | null>(null);
  const [error, setError] = createSignal<string | null>(null);
  const [busy, setBusy] = createSignal(false);

  async function refreshStatus(): Promise<void> {
    const res = await fetch('/api/ai/teacher/status');
    if (res.ok) setStatus((await res.json()) as TeacherStatus);
  }

  onMount(() => void refreshStatus());

  async function analyze(): Promise<void> {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const body: Record<string, unknown> = {
        text: text(),
        instruction: instruction(),
        receiver_id: receiverId(),
        mode: mode(),
      };
      const freq = freqHz().trim() === '' ? null : Number(freqHz());
      if (freq !== null && Number.isFinite(freq)) body.freq_hz = Math.round(freq);
      const res = await fetch('/api/ai/teacher/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const detail = (await res.json().catch(() => ({}))).detail ?? `HTTP ${res.status}`;
        throw new Error(String(detail));
      }
      setResult((await res.json()) as TeacherResult);
      await refreshStatus();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Teacher request failed');
    } finally {
      setBusy(false);
    }
  }

  const hint = () => {
    const s = status();
    if (!s) return 'Loading teacher status…';
    if (!s.enabled) {
      return 'Teacher disabled — set OPENWEBRX_AI__TEACHER_ENABLED=1 (and a model) on the server to enable.';
    }
    if (!s.model) {
      return 'Teacher enabled but no model set — set OPENWEBRX_AI__TEACHER_MODEL (e.g. llama3.1) on the server.';
    }
    return '';
  };

  return (
    <div class="space-y-5">
      <Show when={status()}>
        {(s) => (
          <p class="text-xs text-base-300">
            {s().configured ? (
              <>
                Teacher: <span class="text-base-100">{s().model}</span> @ {s().base_url}
                {s().api_key_configured ? ' · API key configured' : ' · no API key (local provider?)'}
              </>
            ) : (
              hint()
            )}{' '}
            · labeled examples recorded: {s().examples}
            <Show when={s().dataset && Object.keys(s().dataset!.by_decoder).length > 0}>
              {' · by decoder: '}
              {Object.entries(s().dataset!.by_decoder)
                .map(([k, v]) => `${k} ×${v}`)
                .join(', ')}
            </Show>
          </p>
        )}
      </Show>
      <Show when={error()}>
        <p class="text-xs text-rose-450">{error()}</p>
      </Show>

      <section class="space-y-2">
        <h3 class="text-xs font-semibold uppercase tracking-wide text-base-300">Ask the teacher</h3>
        <textarea
          class={`${inputCls} w-full font-mono text-xs`}
          rows={4}
          spellcheck={false}
          placeholder="Paste a decode / transcript / log note to review…"
          value={text()}
          onInput={(e) => setText(e.currentTarget.value)}
        />
        <div class="flex flex-wrap items-end gap-2">
          <label class={labelCls}>
            Instruction (optional)
            <input
              class={inputCls}
              placeholder="Check band/mode consistency"
              value={instruction()}
              onInput={(e) => setInstruction(e.currentTarget.value)}
            />
          </label>
          <label class={labelCls}>
            Receiver
            <input
              class={inputCls}
              placeholder="rx-default"
              value={receiverId()}
              onInput={(e) => setReceiverId(e.currentTarget.value)}
            />
          </label>
          <label class={labelCls}>
            Mode
            <input
              class={inputCls}
              placeholder="FT8"
              value={mode()}
              onInput={(e) => setMode(e.currentTarget.value)}
            />
          </label>
          <label class={labelCls}>
            Freq (Hz)
            <input
              class={inputCls}
              type="number"
              placeholder="14074000"
              value={freqHz()}
              onInput={(e) => setFreqHz(e.currentTarget.value)}
            />
          </label>
          <button
            type="button"
            disabled={busy() || text().trim() === ''}
            onClick={() => void analyze()}
            class="rounded bg-base-800 px-3 py-1 text-sm text-base-100 disabled:opacity-50"
          >
            {busy() ? 'Asking…' : 'Ask teacher'}
          </button>
        </div>
        <p class="text-[11px] text-base-400">
          Exchanges are appended to a local labeled dataset on the server — the corpus a future
          local student model trains on. Requires an operator token when auth is enabled.
        </p>
      </section>

      <Show when={result()}>
        {(r) => (
          <section class="space-y-2 rounded border border-base-700 bg-base-850 p-3">
            <div class="whitespace-pre-wrap text-sm text-base-100">{r().teacher_text}</div>
            <div class="text-[11px] text-base-400">
              {r().model} · {r().latency_ms.toFixed(0)} ms · example {r().example_id}
              {r().recorded ? ' · recorded' : ' · NOT recorded (dataset write failed)'}
            </div>
          </section>
        )}
      </Show>
    </div>
  );
}
