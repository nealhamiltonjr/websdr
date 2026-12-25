"""Auth service — invite/token enrollment + roles (slice-77, LAN HTTP v1).

Model (see docs/PLUGIN_SDK-style notes in PROJECT.md):
  * Roles: listener (1) < operator (2) < admin (3).
  * Tokens are bearer secrets shown once at creation; only their
    SHA-256 hashes are persisted (TOML at
    ``$XDG_CONFIG_HOME/openwebrx-plus/auth.toml``).
  * Invites are one-time, expiring enrollment codes (the future QR
    payload): redeeming one mints a role-scoped token and burns the
    invite. Passkey/WebAuthn enrollment replaces the token half once
    the deployment has HTTPS (secure contexts) — the invite + role
    model carries over unchanged.
  * Bootstrap: with zero tokens configured, auth is *disabled* and
    everything is open (trusted-LAN first-run). The first token created
    (unauthenticated, LAN-trusted moment) turns enforcement on for
    every subsequent request.

This module is HTTP-agnostic: api/auth.py adapts it to middleware,
cookies, and routes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import tomllib
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROLE_RANK = {"listener": 1, "operator": 2, "admin": 3}
DEFAULT_INVITE_TTL_HOURS = 72


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class TokenRecord:
    id: str
    label: str
    role: str
    token_hash: str
    created_at: str
    last_used_at: str | None = None
    revoked: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "role": self.role,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
            "revoked": self.revoked,
        }


@dataclass
class InviteRecord:
    role: str
    code_hash: str
    created_at: str
    expires_at: str
    label_hint: str = ""
    used_at: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "used_at": self.used_at,
            "label_hint": self.label_hint,
        }


def _b64u(data: bytes) -> str:
    """Canonical unpadded base64url (credential-id lookup key)."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


@dataclass
class PasskeyRecord:
    """A WebAuthn credential bound to a token identity (slice-82)."""

    credential_id: str  # canonical base64url, unpadded
    token_id: str  # bound TokenRecord.id (the WebAuthn user handle)
    public_key_b64: str  # standard base64 of COSE public key bytes
    sign_count: int = 0
    label: str = ""
    created_at: str = ""
    transports: list[str] = field(default_factory=list)


class AuthService:
    """Process-wide singleton via get_auth_service() (tests reset it)."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or _default_auth_path()
        self._tokens: dict[str, TokenRecord] = {}
        self._invites: list[InviteRecord] = []
        self._passkeys: dict[str, PasskeyRecord] = {}
        # state-id -> (challenge, expires_at_iso, bound token_id or None, kind)
        self._challenges: dict[str, tuple[bytes, str, str | None, str]] = {}
        self._load_sync()

    # -- persistence -----------------------------------------------------

    def _load_sync(self) -> None:
        if not self._path.exists():
            return
        try:
            with self._path.open("rb") as f:
                data = tomllib.load(f)
        except (tomllib.TOMLDecodeError, OSError):
            return
        for raw in data.get("tokens") or []:
            if isinstance(raw, dict) and "id" in raw:
                rec = TokenRecord(
                    id=str(raw["id"]),
                    label=str(raw.get("label", "")),
                    role=str(raw.get("role", "listener")),
                    token_hash=str(raw.get("token_hash", "")),
                    created_at=str(raw.get("created_at", "")),
                    last_used_at=raw.get("last_used_at"),
                    revoked=bool(raw.get("revoked", False)),
                )
                self._tokens[rec.id] = rec
        for raw in data.get("invites") or []:
            if isinstance(raw, dict) and "code_hash" in raw:
                self._invites.append(
                    InviteRecord(
                        role=str(raw.get("role", "listener")),
                        code_hash=str(raw["code_hash"]),
                        created_at=str(raw.get("created_at", "")),
                        expires_at=str(raw.get("expires_at", "")),
                        label_hint=str(raw.get("label_hint", "")),
                        used_at=raw.get("used_at"),
                    )
                )
        for raw in data.get("passkeys") or []:
            if isinstance(raw, dict) and "credential_id" in raw:
                pk_rec = PasskeyRecord(
                    credential_id=str(raw["credential_id"]),
                    token_id=str(raw.get("token_id", "")),
                    public_key_b64=str(raw.get("public_key_b64", "")),
                    sign_count=int(raw.get("sign_count", 0)),
                    label=str(raw.get("label", "")),
                    created_at=str(raw.get("created_at", "")),
                    transports=[str(t) for t in (raw.get("transports") or [])],
                )
                self._passkeys[pk_rec.credential_id] = pk_rec

    def _save_sync(self) -> None:
        import tomli_w

        self._path.parent.mkdir(parents=True, exist_ok=True)
        # tomli_w cannot serialize None — drop unset optional fields
        # (the loader defaults them back to None on read).
        def _clean(record: TokenRecord | InviteRecord | PasskeyRecord) -> dict[str, Any]:
            return {k: v for k, v in asdict(record).items() if v is not None}

        data = {
            "tokens": [_clean(t) for t in self._tokens.values()],
            "invites": [_clean(i) for i in self._invites],
            "passkeys": [_clean(p) for p in self._passkeys.values()],
        }
        with self._path.open("wb") as f:
            tomli_w.dump(data, f)

    @property
    def path(self) -> Path:
        return self._path

    # -- state -----------------------------------------------------------

    def auth_enabled(self) -> bool:
        """Enforcement is on once any non-revoked token exists."""
        return any(not t.revoked for t in self._tokens.values())

    def list_tokens(self) -> list[TokenRecord]:
        return sorted(self._tokens.values(), key=lambda t: t.created_at)

    # -- tokens ----------------------------------------------------------

    def create_token(self, label: str, role: str) -> tuple[TokenRecord, str]:
        """Mint a token; returns (record, plaintext shown exactly once)."""
        if role not in ROLE_RANK:
            raise ValueError(f"unknown role {role!r} (expected {sorted(ROLE_RANK)})")
        plaintext = "owrx_" + secrets.token_urlsafe(32)
        record = TokenRecord(
            id=uuid.uuid4().hex[:16],
            label=label[:80],
            role=role,
            token_hash=_hash(plaintext),
            created_at=_now_iso(),
        )
        self._tokens[record.id] = record
        self._save_sync()
        return record, plaintext

    def verify(self, plaintext: str | None) -> TokenRecord | None:
        if not plaintext:
            return None
        candidate = _hash(plaintext)
        for record in self._tokens.values():
            if record.revoked:
                continue
            if hmac.compare_digest(candidate, record.token_hash):
                record.last_used_at = _now_iso()
                return record
        return None

    def revoke(self, token_id: str) -> bool:
        record = self._tokens.get(token_id)
        if record is None:
            return False
        record.revoked = True
        self._save_sync()
        return True

    # -- invites -----------------------------------------------------------

    def create_invite(
        self, label: str, role: str, ttl_hours: int = DEFAULT_INVITE_TTL_HOURS
    ) -> tuple[InviteRecord, str]:
        """Mint a one-time enrollment code; returns (record, code once)."""
        if role not in ROLE_RANK:
            raise ValueError(f"unknown role {role!r} (expected {sorted(ROLE_RANK)})")
        ttl_hours = max(1, min(int(ttl_hours), 24 * 30))
        code = "owrx_invite_" + secrets.token_urlsafe(24)
        now = datetime.now(UTC)
        record = InviteRecord(
            role=role,
            code_hash=_hash(code),
            created_at=now.isoformat(),
            expires_at=(now + timedelta(hours=ttl_hours)).isoformat(),
            label_hint=label[:80],
        )
        self._invites.append(record)
        self._save_sync()
        return record, code

    def redeem_invite(self, code: str, label: str) -> tuple[TokenRecord, str]:
        """Exchange a one-time invite code for a token.

        Raises ValueError with an operator-readable reason on any
        problem (invalid / expired / already used).
        """
        candidate = _hash(code.strip()) if code else ""
        now = datetime.now(UTC)
        for invite in self._invites:
            if not hmac.compare_digest(candidate, invite.code_hash):
                continue
            if invite.used_at is not None:
                raise ValueError("invite code already used")
            try:
                expires = datetime.fromisoformat(invite.expires_at)
            except ValueError:
                expires = now
            if expires < now:
                raise ValueError("invite code expired")
            invite.used_at = _now_iso()
            record, plaintext = self.create_token(label or invite.label_hint, invite.role)
            self._save_sync()
            return record, plaintext
        raise ValueError("invalid invite code")

    # -- passkeys (WebAuthn credentials bound to token identities) ----------

    def create_challenge(self, kind: str, token_id: str | None) -> tuple[str, bytes]:
        """Mint a one-time WebAuthn challenge; returns (state_id, challenge)."""
        state = secrets.token_urlsafe(24)
        challenge = secrets.token_bytes(32)
        expires = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
        self._challenges[state] = (challenge, expires, token_id, kind)
        return state, challenge

    def pop_challenge(self, state: str) -> tuple[bytes, str | None, str] | None:
        """Consume a challenge (single-use); returns (challenge, token_id, kind)."""
        entry = self._challenges.pop(state, None)
        if entry is None:
            return None
        challenge, expires_at, token_id, kind = entry
        try:
            if datetime.fromisoformat(expires_at) < datetime.now(UTC):
                return None
        except ValueError:
            return None
        return challenge, token_id, kind

    def store_passkey(
        self,
        credential_id: bytes,
        public_key: bytes,
        token_id: str,
        label: str,
        transports: list[str] | None = None,
    ) -> PasskeyRecord:
        record = PasskeyRecord(
            credential_id=_b64u(credential_id),
            token_id=token_id,
            public_key_b64=base64.b64encode(public_key).decode("ascii"),
            label=label[:80],
            created_at=_now_iso(),
            transports=list(transports or []),
        )
        self._passkeys[record.credential_id] = record
        self._save_sync()
        return record

    def get_passkey(self, credential_id_b64u: str) -> PasskeyRecord | None:
        try:
            canonical = _b64u(base64.urlsafe_b64decode(credential_id_b64u + "=" * (-len(credential_id_b64u) % 4)))
        except Exception:  # noqa: BLE001 — malformed id is just "not found"
            return None
        return self._passkeys.get(canonical)

    def get_token(self, token_id: str) -> TokenRecord | None:
        return self._tokens.get(token_id)

    def list_passkeys(self) -> list[PasskeyRecord]:
        return sorted(self._passkeys.values(), key=lambda p: p.created_at)

    def passkeys_for_token(self, token_id: str) -> list[PasskeyRecord]:
        return [p for p in self._passkeys.values() if p.token_id == token_id]

    def update_passkey_sign_count(self, credential_id_b64u: str, sign_count: int) -> None:
        record = self.get_passkey(credential_id_b64u)
        if record is not None:
            record.sign_count = sign_count
            self._save_sync()


def _default_auth_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "openwebrx-plus" / "auth.toml"


_service: AuthService | None = None


def get_auth_service() -> AuthService:
    global _service
    if _service is None:
        _service = AuthService()
    return _service


def reset_auth_service() -> None:
    global _service
    _service = None


__all__ = [
    "ROLE_RANK",
    "AuthService",
    "InviteRecord",
    "PasskeyRecord",
    "TokenRecord",
    "get_auth_service",
    "reset_auth_service",
]
