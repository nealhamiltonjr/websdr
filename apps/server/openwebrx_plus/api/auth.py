"""HTTP auth middleware + enrollment routes (slice-77, LAN HTTP v1).

Enforcement model:
  * Auth disabled (zero tokens configured): everything open — the
    trusted-LAN first-run/bootstrap state.
  * Auth enabled: every /api/* request except the public allowlist
    needs a valid token (Authorization: Bearer, ``owrx_token`` cookie,
    or ``?token=`` for non-browser clients). Reads need listener,
    mutations operator, token/invite management admin.
  * Public: /api/health, /api/auth/status, /api/auth/login,
    /api/auth/enroll.

WebSocket /ws/{id} is checked in ws.py (cookie or ?token=, close 4401)
since HTTP middleware doesn't cover the handshake upgrade the same way
for our purposes. Passkeys/WebAuthn arrive with HTTPS (secure-context
requirement) — the invite→enroll UX and roles carry over unchanged.
"""

from __future__ import annotations

import json
from typing import Any

import structlog
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from ..config import Settings
from ..config.auth import ROLE_RANK, TokenRecord, get_auth_service

log = structlog.get_logger(__name__)

COOKIE_NAME = "owrx_token"
PUBLIC_PATHS = {
    "/api/health",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/enroll",
    "/api/auth/passkey/authenticate/options",
    "/api/auth/passkey/authenticate/verify",
}


def extract_token(request: Request) -> str | None:
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip() or None
    cookie = request.cookies.get(COOKIE_NAME)
    if cookie:
        return cookie
    return request.query_params.get("token")


def required_role(method: str, path: str) -> str:
    if path.startswith("/api/auth/tokens") or path.startswith("/api/auth/invites"):
        return "admin"
    if path.startswith("/api/auth/passkey/register"):
        return "listener"  # any authenticated identity may enroll its own passkey
    if path.startswith("/api/auth/passkeys"):
        return "admin"
    if path == "/api/auth/logout":
        return "listener"
    if method.upper() in ("GET", "HEAD", "OPTIONS"):
        return "listener"
    return "operator"


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Any) -> Response:
        path = request.url.path
        if not path.startswith("/api/") or path in PUBLIC_PATHS:
            response: Response = await call_next(request)
            return response
        service = get_auth_service()
        if not service.auth_enabled():
            request.state.identity = None
            response2: Response = await call_next(request)
            return response2
        identity = service.verify(extract_token(request))
        if identity is None:
            return JSONResponse(
                {"detail": "authentication required (Bearer token or owrx_token cookie)"},
                status_code=401,
            )
        needed = required_role(request.method, path)
        if ROLE_RANK.get(identity.role, 0) < ROLE_RANK[needed]:
            return JSONResponse(
                {"detail": f"role '{identity.role}' cannot {request.method} {path} (needs {needed})"},
                status_code=403,
            )
        request.state.identity = identity
        response3: Response = await call_next(request)
        return response3


def _set_cookie(response: Response, request: Request, plaintext: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        plaintext,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
        max_age=30 * 24 * 3600,
    )


class TokenCreate(BaseModel):
    label: str = ""
    role: str = "listener"


class InviteCreate(BaseModel):
    label: str = ""
    role: str = "listener"
    ttl_hours: int = Field(default=72, ge=1, le=720)


class LoginBody(BaseModel):
    token: str


class EnrollBody(BaseModel):
    code: str
    label: str = ""


class PasskeyRegisterOptions(BaseModel):
    label: str = ""


class PasskeyVerifyBody(BaseModel):
    state: str
    credential: dict[str, Any]
    label: str = ""


def _rp_id(request: Request) -> str:
    from ..config import Settings

    configured = Settings().rp_id.strip()
    if configured:
        return configured
    return request.url.hostname or "localhost"


def _origin(request: Request) -> str:
    return f"{request.url.scheme}://{request.url.netloc}"


def register_auth_routes(app: FastAPI) -> None:
    service = get_auth_service

    @app.get("/api/auth/status")
    async def auth_status() -> dict[str, Any]:
        return {"enabled": service().auth_enabled()}

    @app.get("/api/me")
    async def me(request: Request) -> dict[str, Any]:
        svc = service()
        if not svc.auth_enabled():
            return {"enabled": False, "id": None, "label": "local (auth disabled)", "role": "admin"}
        identity: TokenRecord | None = getattr(request.state, "identity", None)
        if identity is None:
            identity = svc.verify(extract_token(request))
        if identity is None:
            raise HTTPException(status_code=401, detail="authentication required")
        return {
            "enabled": True,
            "id": identity.id,
            "label": identity.label,
            "role": identity.role,
        }

    @app.post("/api/auth/tokens")
    async def create_token(body: TokenCreate, request: Request) -> JSONResponse:
        """Mint a token. Bootstrap: allowed unauthenticated while no
        tokens exist; afterwards the middleware requires admin."""
        try:
            record, plaintext = service().create_token(body.label, body.role)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        log.info("auth token created", token_id=record.id, role=record.role)
        return JSONResponse(
            content={"token": plaintext, **record.to_public_dict()}, status_code=201
        )

    @app.get("/api/auth/tokens")
    async def list_tokens() -> dict[str, Any]:
        svc = service()
        return {"tokens": [t.to_public_dict() for t in svc.list_tokens()]}

    @app.delete("/api/auth/tokens/{token_id}")
    async def revoke_token(token_id: str) -> dict[str, Any]:
        if not service().revoke(token_id):
            raise HTTPException(status_code=404, detail=f"unknown token: {token_id}")
        return {"revoked": token_id}

    @app.post("/api/auth/invites")
    async def create_invite(body: InviteCreate, request: Request) -> dict[str, Any]:
        """Mint a one-time enrollment code (+ app URL carrying it for QR)."""
        try:
            record, code = service().create_invite(body.label, body.role, body.ttl_hours)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        base = str(request.base_url).rstrip("/")
        return {
            "code": code,
            "expires_at": record.expires_at,
            "role": record.role,
            "enroll_url": f"{base}/app/?invite={code}",
        }

    @app.post("/api/auth/enroll")
    async def enroll(body: EnrollBody, request: Request) -> JSONResponse:
        """Redeem a one-time invite code for a token (+ session cookie)."""
        try:
            record, plaintext = service().redeem_invite(body.code, body.label)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        log.info("auth invite redeemed", token_id=record.id, role=record.role)
        response = JSONResponse(
            content={"token": plaintext, "id": record.id, "label": record.label, "role": record.role}
        )
        _set_cookie(response, request, plaintext)
        return response

    @app.post("/api/auth/login")
    async def login(body: LoginBody, request: Request) -> JSONResponse:
        identity = service().verify(body.token)
        if identity is None:
            raise HTTPException(status_code=401, detail="invalid token")
        response = JSONResponse(
            content={"id": identity.id, "label": identity.label, "role": identity.role}
        )
        _set_cookie(response, request, body.token)
        return response

    # -- Passkeys (WebAuthn; requires HTTPS or localhost secure context) --

    @app.get("/api/auth/passkeys")
    async def list_passkeys() -> dict[str, Any]:
        """Passkey metadata for all identities (admin; no key material)."""
        svc = service()
        return {
            "passkeys": [
                {
                    "credential_id": p.credential_id,
                    "token_id": p.token_id,
                    "label": p.label,
                    "created_at": p.created_at,
                    "sign_count": p.sign_count,
                    "transports": p.transports,
                }
                for p in svc.list_passkeys()
            ]
        }

    @app.post("/api/auth/passkey/register/options")
    async def passkey_register_options(
        body: PasskeyRegisterOptions, request: Request
    ) -> dict[str, Any]:
        """Begin passkey enrollment for the authenticated identity."""
        svc = service()
        identity: TokenRecord | None = getattr(request.state, "identity", None)
        if identity is None:
            identity = svc.verify(extract_token(request))
        if identity is None:
            raise HTTPException(
                status_code=401,
                detail="passkey enrollment requires login first (create a token, log in, then enroll)",
            )
        import webauthn
        from webauthn.helpers.structs import PublicKeyCredentialDescriptor, PublicKeyCredentialType

        state, challenge = svc.create_challenge("registration", identity.id)
        exclude = [
            PublicKeyCredentialDescriptor(
                id=webauthn.base64url_to_bytes(pk.credential_id),
                type=PublicKeyCredentialType.PUBLIC_KEY,
            )
            for pk in svc.passkeys_for_token(identity.id)
        ]
        options = webauthn.generate_registration_options(
            rp_id=_rp_id(request),
            rp_name=Settings().rp_name,
            user_name=identity.label or identity.id,
            user_id=identity.id.encode("utf-8"),
            user_display_name=identity.label or identity.id,
            challenge=challenge,
            exclude_credentials=exclude or None,
        )
        return {
            "state": state,
            "label": body.label,
            "options": json.loads(webauthn.options_to_json(options)),
        }

    @app.post("/api/auth/passkey/register/verify")
    async def passkey_register_verify(
        body: PasskeyVerifyBody, request: Request
    ) -> dict[str, Any]:
        svc = service()
        popped = svc.pop_challenge(body.state)
        if popped is None or popped[2] != "registration" or popped[1] is None:
            raise HTTPException(status_code=401, detail="unknown or expired passkey state")
        challenge, token_id, _kind = popped
        assert token_id is not None  # narrowed by the guard above
        import webauthn

        try:
            verified = webauthn.verify_registration_response(
                credential=body.credential,
                expected_challenge=challenge,
                expected_rp_id=_rp_id(request),
                expected_origin=[_origin(request)],
            )
        except Exception as exc:  # noqa: BLE001 — library raises varied errors
            raise HTTPException(
                status_code=422, detail=f"passkey registration failed: {exc}"
            ) from exc
        transports = body.credential.get("response", {}).get("transports") or []
        record = svc.store_passkey(
            verified.credential_id,
            verified.credential_public_key,
            token_id,
            body.label,
            transports=[str(t) for t in transports],
        )
        log.info("passkey registered", token_id=token_id, credential_id=record.credential_id)
        return {"credential_id": record.credential_id, "label": record.label}

    @app.post("/api/auth/passkey/authenticate/options")
    async def passkey_auth_options(request: Request) -> dict[str, Any]:
        """Begin a usernameless passkey login (discoverable credentials)."""
        svc = service()
        import webauthn

        state, challenge = svc.create_challenge("authentication", None)
        options = webauthn.generate_authentication_options(
            rp_id=_rp_id(request), challenge=challenge
        )
        return {"state": state, "options": json.loads(webauthn.options_to_json(options))}

    @app.post("/api/auth/passkey/authenticate/verify")
    async def passkey_auth_verify(
        body: PasskeyVerifyBody, request: Request
    ) -> JSONResponse:
        """Verify a passkey assertion; mint a fresh session token + cookie."""
        svc = service()
        popped = svc.pop_challenge(body.state)
        if popped is None or popped[2] != "authentication":
            raise HTTPException(status_code=401, detail="unknown or expired passkey state")
        challenge, _token_id, _kind = popped
        cred_id = body.credential.get("id") or body.credential.get("rawId") or ""
        record = svc.get_passkey(str(cred_id))
        if record is None:
            raise HTTPException(status_code=401, detail="unknown passkey credential")
        bound = svc.get_token(record.token_id)
        if bound is None or bound.revoked:
            raise HTTPException(status_code=401, detail="passkey identity revoked")
        import base64

        import webauthn

        try:
            verified = webauthn.verify_authentication_response(
                credential=body.credential,
                expected_challenge=challenge,
                expected_rp_id=_rp_id(request),
                expected_origin=[_origin(request)],
                credential_public_key=base64.b64decode(record.public_key_b64),
                credential_current_sign_count=record.sign_count,
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=401, detail=f"passkey authentication failed: {exc}"
            ) from exc
        svc.update_passkey_sign_count(record.credential_id, verified.new_sign_count)
        _new_record, plaintext = svc.create_token(
            f"passkey:{record.label or bound.label}", bound.role
        )
        response = JSONResponse(
            content={
                "id": _new_record.id,
                "label": _new_record.label,
                "role": _new_record.role,
            }
        )
        _set_cookie(response, request, plaintext)
        return response

    @app.post("/api/auth/logout")
    async def logout() -> JSONResponse:
        response = JSONResponse(content={"ok": True})
        response.delete_cookie(COOKIE_NAME, path="/")
        return response


__all__ = ["AuthMiddleware", "register_auth_routes"]
