/** AccessPanel — token/invite/passkey administration (slice-84).
 *
 *  Rendered as the Settings "Access" section. Token and invite
 *  management are admin-only server-side; passkey enrollment is
 *  available to any authenticated identity. Secrets (token plaintext,
 *  invite codes) are shown exactly once after creation.
 */

import { createSignal, For, onMount, Show, type JSX } from 'solid-js';

import { fetchMe, passkeyRegister, type MeInfo } from '../lib/authClient';

interface TokenRow {
  id: string;
  label: string;
  role: string;
  created_at: string;
  last_used_at: string | null;
  revoked: boolean;
}

interface PasskeyRow {
  credential_id: string;
  token_id: string;
  label: string;
  created_at: string;
  sign_count: number;
}

const ROLES = ['listener', 'operator', 'admin'] as const;

export function AccessPanel(): JSX.Element {
  const [me, setMe] = createSignal<MeInfo | null>(null);
  const [tokens, setTokens] = createSignal<TokenRow[]>([]);
  const [passkeys, setPasskeys] = createSignal<PasskeyRow[]>([]);
  const [error, setError] = createSignal<string | null>(null);
  const [notice, setNotice] = createSignal<string | null>(null);
  const [newLabel, setNewLabel] = createSignal('');
  const [newRole, setNewRole] = createSignal<string>('listener');
  const [inviteLabel, setInviteLabel] = createSignal('');
  const [inviteRole, setInviteRole] = createSignal<string>('listener');
  const [secret, setSecret] = createSignal<{ kind: string; value: string; url?: string } | null>(null);
  const [pkLabel, setPkLabel] = createSignal('');
  const [busy, setBusy] = createSignal(false);

  async function refreshTokens(): Promise<void> {
    const res = await fetch('/api/auth/tokens');
    if (res.ok) setTokens(((await res.json()).tokens ?? []) as TokenRow[]);
    const pk = await fetch('/api/auth/passkeys');
    if (pk.ok) setPasskeys(((await pk.json()).passkeys ?? []) as PasskeyRow[]);
  }

  onMount(async () => {
    setMe(await fetchMe());
    await refreshTokens();
  });

  async function safe(path: string, init?: RequestInit): Promise<Record<string, unknown>> {
    const res = await fetch(path, init);
    if (!res.ok) {
      const detail = (await res.json().catch(() => ({}))).detail ?? `HTTP ${res.status}`;
      throw new Error(String(detail));
    }
    return (await res.json().catch(() => ({}))) as Record<string, unknown>;
  }

  async function createToken(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const out = await safe('/api/auth/tokens', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ label: newLabel(), role: newRole() }),
      });
      setSecret({ kind: 'Token (shown once — store it now)', value: String(out.token) });
      await refreshTokens();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed');
    } finally {
      setBusy(false);
    }
  }

  async function createInvite(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const out = await safe('/api/auth/invites', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ label: inviteLabel(), role: inviteRole(), ttl_hours: 72 }),
      });
      setSecret({
        kind: 'Invite code (shown once)',
        value: String(out.code),
        url: String(out.enroll_url ?? ''),
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed');
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id: string): Promise<void> {
    if (!confirm('Revoke this token? Devices using it lose access immediately.')) return;
    try {
      await fetch(`/api/auth/tokens/${id}`, { method: 'DELETE' });
      await refreshTokens();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed');
    }
  }

  async function enrollPasskey(): Promise<void> {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await passkeyRegister(pkLabel() || 'My passkey');
      setNotice('Passkey enrolled for this browser/device.');
      await refreshTokens();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Passkey enrollment failed');
    } finally {
      setBusy(false);
    }
  }

  const isAdmin = () => me()?.role === 'admin';

  return (
    <div class="space-y-5">
      <p class="text-xs text-base-300">
        Signed in as <span class="text-base-100">{me()?.label ?? '…'}</span> ({me()?.role ?? '?'})
        {!me()?.enabled && ' — auth is currently disabled (no tokens exist yet)'}
      </p>
      <Show when={error()}>
        <p class="text-xs text-rose-450">{error()}</p>
      </Show>
      <Show when={notice()}>
        <p class="text-xs text-cyan-300">{notice()}</p>
      </Show>
      <Show when={secret()}>
        {(s) => (
          <div class="rounded border border-amber-450/50 bg-amber-450/10 p-3">
            <div class="text-xs font-semibold text-amber-450">{s().kind}</div>
            <div class="mt-1 break-all font-mono text-sm text-base-100">{s().value}</div>
            <Show when={s().url}>
              <div class="mt-1 break-all text-xs text-base-300">{s().url}</div>
            </Show>
          </div>
        )}
      </Show>

      <section class="space-y-2">
        <h3 class="text-xs font-semibold uppercase tracking-wide text-base-300">Passkey</h3>
        <div class="flex gap-2">
          <input
            class="flex-1 rounded bg-base-800 px-2 py-1 text-sm text-base-100"
            placeholder="Passkey label (e.g. Shack PC)"
            value={pkLabel()}
            onInput={(e) => setPkLabel(e.currentTarget.value)}
          />
          <button
            type="button"
            disabled={busy()}
            onClick={() => void enrollPasskey()}
            class="rounded bg-base-800 px-3 py-1 text-sm text-base-100 disabled:opacity-50"
          >
            Enroll passkey…
          </button>
        </div>
        <p class="text-[11px] text-base-400">
          Requires HTTPS or localhost (secure context). Registered passkeys let you sign in with
          fingerprint/face/security key instead of a token.
        </p>
        <Show when={passkeys().length > 0}>
          <ul class="text-xs text-base-300">
            <For each={passkeys()}>
              {(p) => (
                <li>
                  {p.label || p.credential_id.slice(0, 8)} — sign-ins {p.sign_count} — {p.created_at}
                </li>
              )}
            </For>
          </ul>
        </Show>
      </section>

      <Show
        when={isAdmin()}
        fallback={
          <p class="text-xs text-base-400">
            Token and invite administration requires an admin token. (Bootstrap: the first token
            ever created may be minted unauthenticated on a trusted LAN.)
          </p>
        }
      >
        <section class="space-y-2">
          <h3 class="text-xs font-semibold uppercase tracking-wide text-base-300">Tokens</h3>
          <ul class="space-y-1 text-xs text-base-200">
            <For each={tokens()}>
              {(t) => (
                <li class="flex items-center gap-2">
                  <span class="flex-1">
                    {t.label || '(unlabeled)'} · {t.role} · created {t.created_at}
                    {t.revoked ? ' · REVOKED' : ''}
                  </span>
                  <Show when={!t.revoked}>
                    <button
                      type="button"
                      class="rounded bg-base-800 px-2 py-0.5 text-rose-450"
                      onClick={() => void revoke(t.id)}
                    >
                      Revoke
                    </button>
                  </Show>
                </li>
              )}
            </For>
          </ul>
          <div class="flex gap-2">
            <input
              class="flex-1 rounded bg-base-800 px-2 py-1 text-sm text-base-100"
              placeholder="Token label"
              value={newLabel()}
              onInput={(e) => setNewLabel(e.currentTarget.value)}
            />
            <select
              class="rounded bg-base-800 px-2 py-1 text-sm text-base-100"
              value={newRole()}
              onChange={(e) => setNewRole(e.currentTarget.value)}
            >
              {ROLES.map((r) => (
                <option value={r}>{r}</option>
              ))}
            </select>
            <button
              type="button"
              disabled={busy()}
              onClick={() => void createToken()}
              class="rounded bg-base-800 px-3 py-1 text-sm text-base-100 disabled:opacity-50"
            >
              Create token
            </button>
          </div>
        </section>

        <section class="space-y-2">
          <h3 class="text-xs font-semibold uppercase tracking-wide text-base-300">Invites</h3>
          <div class="flex gap-2">
            <input
              class="flex-1 rounded bg-base-800 px-2 py-1 text-sm text-base-100"
              placeholder="Invite label (e.g. guest browser)"
              value={inviteLabel()}
              onInput={(e) => setInviteLabel(e.currentTarget.value)}
            />
            <select
              class="rounded bg-base-800 px-2 py-1 text-sm text-base-100"
              value={inviteRole()}
              onChange={(e) => setInviteRole(e.currentTarget.value)}
            >
              {ROLES.map((r) => (
                <option value={r}>{r}</option>
              ))}
            </select>
            <button
              type="button"
              disabled={busy()}
              onClick={() => void createInvite()}
              class="rounded bg-base-800 px-3 py-1 text-sm text-base-100 disabled:opacity-50"
            >
              Create invite
            </button>
          </div>
          <p class="text-[11px] text-base-400">
            The enrollment link can be shared as a QR code (any QR generator); it opens this app
            with the invite prefilled. Links expire after 72 h and work once.
          </p>
        </section>
      </Show>
    </div>
  );
}
