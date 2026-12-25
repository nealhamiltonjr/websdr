/** Browser auth client helpers (slice-84): status/me + WebAuthn flows.
 *
 *  Shared by LoginGate (authenticate) and the Settings Access panel
 *  (register). Passkeys require a secure context (HTTPS or localhost);
 *  callers feature-detect `PublicKeyCredential` before offering them.
 */

export interface MeInfo {
  enabled: boolean;
  id: string | null;
  label: string;
  role: string;
}

export async function fetchAuthStatus(): Promise<boolean> {
  const res = await fetch('/api/auth/status');
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return Boolean((await res.json()).enabled);
}

export async function fetchMe(): Promise<MeInfo | null> {
  const res = await fetch('/api/me');
  if (!res.ok) return null;
  return (await res.json()) as MeInfo;
}

export function b64urlDecode(s: string): Uint8Array {
  const pad = '='.repeat((4 - (s.length % 4)) % 4);
  const bin = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'));
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes;
}

function decodeCredentialOptions(options: Record<string, unknown>): void {
  if (typeof options.challenge === 'string') {
    options.challenge = b64urlDecode(options.challenge);
  }
  const user = options.user as Record<string, unknown> | undefined;
  if (user && typeof user.id === 'string') user.id = b64urlDecode(user.id);
  for (const key of ['allowCredentials', 'excludeCredentials'] as const) {
    const list = options[key] as Array<Record<string, unknown>> | undefined;
    if (list) {
      for (const cred of list) {
        if (typeof cred.id === 'string') cred.id = b64urlDecode(cred.id);
      }
    }
  }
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

/** Discoverable-credential login; cookie is set by the server. */
export async function passkeyAuthenticate(): Promise<void> {
  const { state, options } = await postJson('/api/auth/passkey/authenticate/options', {});
  decodeCredentialOptions(options as Record<string, unknown>);
  const cred = (await navigator.credentials.get({
    publicKey: options as PublicKeyCredentialRequestOptions,
  })) as PublicKeyCredential | null;
  if (!cred) throw new Error('no passkey selected');
  await postJson('/api/auth/passkey/authenticate/verify', {
    state,
    credential: cred.toJSON(),
  });
}

/** Enroll a passkey for the currently authenticated identity. */
export async function passkeyRegister(label: string): Promise<void> {
  const { state, options } = await postJson('/api/auth/passkey/register/options', { label });
  decodeCredentialOptions(options as Record<string, unknown>);
  const cred = (await navigator.credentials.create({
    publicKey: options as PublicKeyCredentialCreationOptions,
  })) as PublicKeyCredential | null;
  if (!cred) throw new Error('passkey creation cancelled');
  await postJson('/api/auth/passkey/register/verify', {
    state,
    credential: cred.toJSON(),
    label,
  });
}
