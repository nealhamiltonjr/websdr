/** LoginGate — invite/token enrollment + login (slice-77, LAN HTTP v1).
 *
 *  When the server has no tokens configured, auth is disabled and the
 *  app renders immediately (trusted-LAN bootstrap). Otherwise the gate
 *  checks /api/me: a valid owrx_token cookie (set by /api/auth/login or
 *  /api/auth/enroll) passes through; anything else shows the login /
 *  enrollment form. Invite codes can arrive as ?invite=... in the URL
 *  (the QR-code enrollment link) and are prefilled.
 *
 *  Passkey enrollment arrives with HTTPS — this gate's UX (invite code
 *  → device credential) is unchanged by that upgrade.
 */

import { createSignal, onMount, Show, type JSX } from 'solid-js';

type GateState = 'checking' | 'ready' | 'login';

export function LoginGate(props: { children: JSX.Element }): JSX.Element {
  const [state, setState] = createSignal<GateState>('checking');
  const [mode, setMode] = createSignal<'token' | 'invite'>('token');
  const [code, setCode] = createSignal('');
  const [label, setLabel] = createSignal('');
  const [error, setError] = createSignal<string | null>(null);
  const [busy, setBusy] = createSignal(false);

  onMount(async () => {
    try {
      const st = await (await fetch('/api/auth/status')).json();
      if (!st.enabled) {
        setState('ready');
        return;
      }
      const me = await fetch('/api/me');
      if (me.ok) {
        setState('ready');
        return;
      }
      const invite = new URLSearchParams(window.location.search).get('invite');
      if (invite) {
        setMode('invite');
        setCode(invite);
      }
      setState('login');
    } catch {
      // Server unreachable: let the app render and surface its own errors
      // (the flight-recorder beacon captures fetch failures).
      setState('ready');
    }
  });

  function b64urlDecode(s: string): Uint8Array {
    const pad = '='.repeat((4 - (s.length % 4)) % 4);
    const bin = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'));
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return bytes;
  }

  async function passkeyLogin(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const optsRes = await fetch('/api/auth/passkey/authenticate/options', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      if (!optsRes.ok) throw new Error(`HTTP ${optsRes.status}`);
      const { state, options } = await optsRes.json();
      options.challenge = b64urlDecode(options.challenge);
      for (const cred of options.allowCredentials ?? []) cred.id = b64urlDecode(cred.id);
      const cred = (await navigator.credentials.get({
        publicKey: options,
      })) as PublicKeyCredential | null;
      if (!cred) throw new Error('no passkey selected');
      const verifyRes = await fetch('/api/auth/passkey/authenticate/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ state, credential: cred.toJSON() }),
      });
      if (!verifyRes.ok) {
        const detail = (await verifyRes.json().catch(() => ({}))).detail ?? `HTTP ${verifyRes.status}`;
        setError(String(detail));
        return;
      }
      window.location.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Passkey login failed');
    } finally {
      setBusy(false);
    }
  }

  async function submit(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const path = mode() === 'invite' ? '/api/auth/enroll' : '/api/auth/login';
      const body =
        mode() === 'invite'
          ? { code: code(), label: label() }
          : { token: code() };
      const res = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const detail = (await res.json().catch(() => ({}))).detail ?? `HTTP ${res.status}`;
        setError(String(detail));
        return;
      }
      // Strip any ?invite= from the URL, then reload into the app.
      const url = new URL(window.location.href);
      url.searchParams.delete('invite');
      window.history.replaceState({}, '', url.toString());
      window.location.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Login failed');
    } finally {
      setBusy(false);
    }
  }

  return (
    <Show
      when={state() === 'ready'}
      fallback={
        <Show
          when={state() === 'login'}
          fallback={
            <div class="flex h-screen items-center justify-center bg-base-950 text-base-300">
              Connecting…
            </div>
          }
        >
          <div class="flex h-screen items-center justify-center bg-base-950 p-4">
            <form
              class="w-full max-w-sm rounded-lg border border-base-700 bg-base-850 p-6 shadow-2xl"
              onSubmit={(e) => {
                e.preventDefault();
                void submit();
              }}
            >
              <h1 class="mb-1 text-lg font-semibold text-base-100">OpenWebRX+</h1>
              <p class="mb-4 text-xs text-base-300">
                {mode() === 'invite'
                  ? 'Enter your invite code to enroll this browser.'
                  : 'Enter your access token to continue.'}
              </p>
              <div class="mb-3 flex gap-2">
                <button
                  type="button"
                  classList={{
                    'rounded bg-cyan-450/20 px-2 py-1 text-xs text-cyan-300': mode() === 'token',
                    'rounded bg-base-800 px-2 py-1 text-xs text-base-300': mode() !== 'token',
                  }}
                  onClick={() => setMode('token')}
                >
                  Token
                </button>
                <button
                  type="button"
                  classList={{
                    'rounded bg-cyan-450/20 px-2 py-1 text-xs text-cyan-300': mode() === 'invite',
                    'rounded bg-base-800 px-2 py-1 text-xs text-base-300': mode() !== 'invite',
                  }}
                  onClick={() => setMode('invite')}
                >
                  Invite code
                </button>
              </div>
              <label class="mb-3 block">
                <span class="mb-1 block text-[11px] text-base-300">
                  {mode() === 'invite' ? 'Invite code' : 'Access token'}
                </span>
                <input
                  class="w-full rounded bg-base-800 px-2 py-1.5 font-mono text-sm text-base-100"
                  value={code()}
                  onInput={(e) => setCode(e.currentTarget.value)}
                  autocomplete="off"
                  spellcheck={false}
                />
              </label>
              <Show when={mode() === 'invite'}>
                <label class="mb-3 block">
                  <span class="mb-1 block text-[11px] text-base-300">Your label (device name)</span>
                  <input
                    class="w-full rounded bg-base-800 px-2 py-1.5 text-sm text-base-100"
                    value={label()}
                    onInput={(e) => setLabel(e.currentTarget.value)}
                    placeholder="e.g. Shack PC"
                  />
                </label>
              </Show>
              <Show when={error()}>
                <p class="mb-3 text-xs text-rose-450">{error()}</p>
              </Show>
              <button
                type="submit"
                disabled={busy() || !code()}
                class="w-full rounded bg-cyan-450/80 px-3 py-1.5 text-sm font-medium text-base-950 disabled:opacity-50"
              >
                {busy() ? 'Please wait…' : mode() === 'invite' ? 'Enroll this browser' : 'Log in'}
              </button>
              <Show when={typeof window !== 'undefined' && 'PublicKeyCredential' in window}>
                <button
                  type="button"
                  disabled={busy()}
                  onClick={() => void passkeyLogin()}
                  class="mt-2 w-full rounded bg-base-800 px-3 py-1.5 text-sm text-base-100 disabled:opacity-50"
                >
                  Use passkey (fingerprint / face / security key)
                </button>
                <p class="mt-2 text-[11px] text-base-400">
                  Passkeys need HTTPS (or localhost) and a prior enrollment from a logged-in session.
                </p>
              </Show>
            </form>
          </div>
        </Show>
      }
    >
      {props.children}
    </Show>
  );
}
