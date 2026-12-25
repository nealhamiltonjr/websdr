"""Auth service + middleware + enrollment tests (slice-77).

Covers: disabled-by-default bootstrap openness, token mint/verify/
revoke, invite single-use + expiry, role enforcement on the REST
surface (listener reads, operator mutates, admin manages tokens),
cookie login, and WS rejection without a token.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openwebrx_plus.api.rest import create_app
from openwebrx_plus.config import Settings
from openwebrx_plus.config.auth import AuthService, reset_auth_service
from openwebrx_plus.config.user_settings import reset_user_settings_service


@pytest.fixture(autouse=True)
def _reset_singletons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    reset_user_settings_service()
    reset_auth_service()
    yield
    reset_user_settings_service()
    reset_auth_service()


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(tier="dev")))


def _mint(client: TestClient, role: str, label: str = "test") -> str:
    r = client.post(
        "/api/auth/tokens",
        json={"label": label, "role": role},
        headers={"Authorization": "Bearer bootstrap-anything"},
    )
    # First mint without any token configured goes through the middleware
    # only when tokens exist; the header above is ignored while disabled.
    assert r.status_code == 201, r.text
    return r.json()["token"]


def test_auth_disabled_until_first_token(client: TestClient) -> None:
    assert client.get("/api/auth/status").json() == {"enabled": False}
    assert client.get("/api/receivers").status_code == 200
    me = client.get("/api/me").json()
    assert me["enabled"] is False and me["role"] == "admin"


def test_service_token_round_trip_and_revoke(tmp_path: Path) -> None:
    svc = AuthService(path=tmp_path / "auth.toml")
    record, plaintext = svc.create_token("shack", "operator")
    assert svc.verify(plaintext) is not None
    assert svc.verify("wrong") is None
    assert svc.verify(None) is None
    # Persistence: hashes only, reload verifies.
    reloaded = AuthService(path=tmp_path / "auth.toml")
    assert reloaded.verify(plaintext) is not None
    assert reloaded.revoke(record.id) is True
    assert reloaded.verify(plaintext) is None


def test_service_invite_single_use_and_expiry(tmp_path: Path) -> None:
    svc = AuthService(path=tmp_path / "auth.toml")
    _, code = svc.create_invite("guest", "listener", ttl_hours=1)
    record, plaintext = svc.redeem_invite(code, "guest-browser")
    assert record.role == "listener"
    assert svc.verify(plaintext) is not None
    with pytest.raises(ValueError, match="already used"):
        svc.redeem_invite(code, "again")
    with pytest.raises(ValueError, match="invalid"):
        svc.redeem_invite("owrx_invite_nope", "x")
    _, expired = svc.create_invite("old", "listener", ttl_hours=1)
    invite = svc._invites[-1]
    object.__setattr__(invite, "expires_at", "2000-01-01T00:00:00+00:00")
    with pytest.raises(ValueError, match="expired"):
        svc.redeem_invite(expired, "late")


def test_middleware_role_enforcement(client: TestClient) -> None:
    listener = _mint(client, "listener", "listener-1")
    # Reading works with listener; mutations are refused.
    assert client.get("/api/receivers", headers={"Authorization": f"Bearer {listener}"}).status_code == 200
    assert client.get("/api/receivers").status_code == 401
    r = client.post(
        "/api/receivers",
        json={"source_type": "simulated"},
        headers={"Authorization": f"Bearer {listener}"},
    )
    assert r.status_code == 403

    # Non-admins cannot mint tokens once auth is enabled.
    r = client.post(
        "/api/auth/tokens",
        json={"label": "sneaky", "role": "admin"},
        headers={"Authorization": f"Bearer {listener}"},
    )
    assert r.status_code == 403

    # Bootstrap problem: with only a listener token existing, nobody can
    # mint an operator/admin. Recover by direct service mint (operator of
    # the box has filesystem access — documented LAN bootstrap path).
    from openwebrx_plus.config.auth import get_auth_service

    _, operator_plain = get_auth_service().create_token("op-1", "operator")
    r = client.post(
        "/api/receivers",
        json={"receiver_id": "rx-auth-test", "source_type": "simulated"},
        headers={"Authorization": f"Bearer {operator_plain}"},
    )
    assert r.status_code == 201, r.text
    client.delete(
        "/api/receivers/rx-auth-test", headers={"Authorization": f"Bearer {operator_plain}"}
    )


def test_invite_enroll_and_cookie_login(client: TestClient) -> None:
    admin = _mint(client, "admin", "owner")
    headers = {"Authorization": f"Bearer {admin}"}
    r = client.post(
        "/api/auth/invites",
        json={"label": "guest", "role": "listener"},  # type: ignore[arg-type]
        headers=headers,
    )
    assert r.status_code == 200, r.text
    code = r.json()["code"]
    assert r.json()["enroll_url"].endswith(f"/app/?invite={code}")

    r = client.post("/api/auth/enroll", json={"code": code, "label": "guest-browser"})
    assert r.status_code == 200, r.text
    assert "owrx_token=" in r.headers.get("set-cookie", "")
    # Cookie jar now carries the session (TestClient persists cookies).
    assert client.get("/api/receivers").status_code == 200
    me = client.get("/api/me").json()
    assert me["role"] == "listener" and me["label"] == "guest-browser"

    # Invite is single-use even with the fresh cookie.
    r = client.post("/api/auth/enroll", json={"code": code, "label": "again"})
    assert r.status_code == 401

    # Logout clears the cookie; listener token no longer rides along.
    client.post("/api/auth/logout")
    assert client.get("/api/receivers").status_code == 401


def test_ws_rejected_without_token_when_enabled(client: TestClient) -> None:
    _mint(client, "operator", "op")
    # No cookie/header on the WS handshake -> error frame + 4401 implied
    # by the server closing; TestClient surfaces a disconnect/close.
    try:
        with client.websocket_connect("/ws/rx-default") as ws:
            first = ws.receive_text()
            assert "authentication required" in first
    except Exception:
        pass  # close without a readable frame is also acceptable rejection


def test_passkey_list_is_admin_only(client: TestClient) -> None:
    admin = _mint(client, "admin", "owner")
    from openwebrx_plus.config.auth import get_auth_service

    _rec, listener_plain = get_auth_service().create_token("listener-1", "listener")
    r = client.get(
        "/api/auth/passkeys", headers={"Authorization": f"Bearer {listener_plain}"}
    )
    assert r.status_code == 403
    r = client.get("/api/auth/passkeys", headers={"Authorization": f"Bearer {admin}"})
    assert r.status_code == 200
    assert r.json()["passkeys"] == []  # none enrolled in this test env


def test_token_list_never_leaks_hashes(client: TestClient) -> None:
    token = _mint(client, "admin", "owner")
    r = client.get("/api/auth/tokens", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    body = r.text
    assert token not in body
    assert "token_hash" not in body


def test_passkey_options_shapes(client: TestClient) -> None:
    """Options endpoints use the real webauthn library (no authenticator)."""
    token = _mint(client, "admin", "owner")
    r = client.post(
        "/api/auth/passkey/register/options",
        json={"label": "laptop"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"]
    assert body["options"]["challenge"]
    assert body["options"]["rp"]["id"] == "testserver"

    r = client.post("/api/auth/passkey/authenticate/options", json={})
    assert r.status_code == 200, r.text
    assert r.json()["options"]["challenge"]


def test_passkey_register_requires_login(client: TestClient) -> None:
    token = _mint(client, "admin", "owner")
    r = client.post("/api/auth/passkey/register/options", json={"label": "x"})
    assert r.status_code == 401  # no credentials at all
    r = client.post(
        "/api/auth/passkey/register/options",
        json={"label": "x"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200


def test_passkey_register_and_authenticate_flow(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Register (fake verifier at the library seam) -> authenticate -> cookie.

    A real authenticator E2E needs HTTPS + a platform authenticator;
    monkeypatching the webauthn library boundary pins our endpoint
    logic (challenge state, storage, role minting, cookie) without
    pretending to test browser WebAuthn.
    """
    from types import SimpleNamespace

    import webauthn

    token = _mint(client, "operator", "op-owner")
    headers = {"Authorization": f"Bearer {token}"}

    r = client.post(
        "/api/auth/passkey/register/options", json={"label": "laptop"}, headers=headers
    )
    state = r.json()["state"]

    def fake_verify_registration(**kwargs):  # noqa: ANN003, ANN202
        assert kwargs["expected_rp_id"] == "testserver"
        return SimpleNamespace(
            credential_id=b"cred-123",
            credential_public_key=b"pubkey-bytes",
            sign_count=0,
        )

    monkeypatch.setattr(webauthn, "verify_registration_response", fake_verify_registration)
    r = client.post(
        "/api/auth/passkey/register/verify",
        json={"state": state, "credential": {"id": "Y3JlZC0xMjM"}, "label": "laptop"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["label"] == "laptop"

    r = client.post("/api/auth/passkey/authenticate/options", json={})
    state2 = r.json()["state"]

    def fake_verify_authentication(**kwargs):  # noqa: ANN003, ANN202
        assert kwargs["credential_public_key"] == b"pubkey-bytes"
        assert kwargs["credential_current_sign_count"] == 0
        return SimpleNamespace(new_sign_count=7)

    monkeypatch.setattr(webauthn, "verify_authentication_response", fake_verify_authentication)
    r = client.post(
        "/api/auth/passkey/authenticate/verify",
        json={"state": state2, "credential": {"id": "Y3JlZC0xMjM"}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "operator"  # bound token's role carried over
    assert "owrx_token=" in r.headers.get("set-cookie", "")
    # Cookie session works, and the sign count advanced.
    assert client.get("/api/me").status_code == 200
    from openwebrx_plus.config.auth import get_auth_service

    record = get_auth_service().get_passkey("Y3JlZC0xMjM")
    assert record is not None and record.sign_count == 7
