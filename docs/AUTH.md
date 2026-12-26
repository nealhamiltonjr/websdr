# Auth status — implemented, intentionally disabled (pinned 2026-12-26)

**Decision (project owner, 2026-12-26):** authentication is not a
current concern. The machinery is built and tested; the live LAN
deployment deliberately runs with it **off**. This document pins
that state so future work doesn't re-litigate it.

## Current live state (verified 2026-12-26)

- `GET /api/auth/status` → `{"enabled": false}` on
  `http://192.168.1.13:8073`.
- Why: auth is disabled-by-default bootstrap (slice-77). With zero
  tokens in `auth.toml`, everything is open — the trusted-LAN
  first-run mode. No token has been minted on the live volume, and
  none will be until the owner asks.
- The live stack is LAN-only at the moment. **Never expose this
  deployment to the internet in this state.**

## What is implemented (kept working, not removed)

- Invite/token enrollment: SHA-256-hashed bearer tokens (shown once),
  roles `listener < operator < admin`, one-time expiring invites,
  HttpOnly cookies, WebSocket 4401 rejection (slice-77).
- Token-admin UI: Settings → Access (slice-84).
- Passkeys: WebAuthn registration/authentication via the `webauthn`
  library, credential storage, sign-count tracking, LoginGate button
  (slice-82); library-seam fake tests pass; TLS transport verified
  live with a self-signed cert (slice-92).
- The `auth.py` config service (`apps/server/openwebrx_plus/config/auth.py`)
  remains the single enforcement point the moment a token exists.

## How to enable (when the owner asks)

1. Settings → Access → create the first admin token (shown once;
   this unauthenticated LAN moment is the bootstrap trust point).
   Enforcement turns on for every subsequent request immediately.
2. Issue listener/operator tokens or invite codes per person.
3. For passkeys and any internet exposure: terminate HTTPS with a
   trusted certificate on a DNS name first (`link.`/`tls_cert_file`
   settings; secure contexts require it), then enroll authenticators.
   Real-authenticator ceremony E2E is still pending that + a device.

## Pinned follow-ups (only when auth is un-deferred)

- Real passkey ceremony on a trusted-cert/DNS deployment.
- Internet-sharing hardening review (rate limits, invite UX/QR).

Until then, commits should keep auth tests green but must not change
the disabled-by-default live posture.
