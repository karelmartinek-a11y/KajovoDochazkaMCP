from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import Response

from app.config import Settings
from app.db.models import AppSettings, Base
from app.security import sessions
from app.security.crypto import decrypt_secret, encrypt_secret, oauth_browser_cookie
from app.services import external_auth
from scripts.upgrade_envelopes import upgrade_envelopes


@pytest.fixture
def settings():
    return Settings(database_url="sqlite://", session_secret=secrets.token_urlsafe(32))


@pytest.fixture
def db(settings):
    engine = create_engine(settings.database_url)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_envelope_and_smtp_upgrade(db, settings):
    key = settings.session_secret
    value = secrets.token_urlsafe(32)
    old = Fernet(Fernet.generate_key())

    def read_old(value, *, secret):
        assert secret == key
        return old.decrypt(value.removeprefix("enc:v1:")).decode()

    legacy = "enc:v1:" + old.encrypt(value.encode()).decode()
    current = encrypt_secret(value, secret=key)
    db.add_all(AppSettings(smtp_password=v) for v in (None, value, legacy, current))
    db.commit()
    assert upgrade_envelopes(db, settings, read_legacy=read_old) == 2
    db.commit()
    db.expire_all()
    rows = db.query(AppSettings).order_by(AppSettings.id).all()
    assert rows[0].smtp_password is None
    encrypted = [r.smtp_password for r in rows[1:]]
    assert len(set(encrypted)) == 3 and encrypted[-1] == current
    assert all(
        v.startswith("enc:v2:") and decrypt_secret(v, secret=key) == value for v in encrypted
    )
    assert upgrade_envelopes(db, settings, read_legacy=read_old) == 0
    for invalid in [current[:-12], "enc:v2:!", "enc:v1:bad", "enc:v9:bad", value]:
        with pytest.raises(ValueError):
            decrypt_secret(invalid, secret=key)
    with pytest.raises(ValueError):
        decrypt_secret(current, secret=secrets.token_urlsafe(32))


def test_upgrade_failure_rolls_back(db, settings):
    value = secrets.token_urlsafe(32)
    db.add_all([AppSettings(smtp_password=value), AppSettings(smtp_password="enc:v1:bad")])
    db.commit()
    with pytest.raises(ValueError), db.begin():
        upgrade_envelopes(db, settings, read_legacy=decrypt_secret)
    assert db.get(AppSettings, 1).smtp_password == value


def test_admin_cookie_does_not_store_identity(settings):
    from http.cookies import SimpleCookie

    response = Response()
    sessions.set_admin_session(response, settings=settings)
    cookie = SimpleCookie(response.headers["set-cookie"])[settings.admin_session_cookie]
    assert cookie["httponly"] and cookie["secure"] and cookie["samesite"] == "lax"
    data = json.loads(base64.urlsafe_b64decode(cookie.value.split(".")[0] + "=="))
    assert set(data) == {"role", "iat", "jti"}

    def read(value):
        request = Request(
            {"type": "http", "headers": [(b"cookie", f"{cookie.key}={value}".encode())]}
        )
        return sessions.get_admin_session(request, settings).username

    def legacy(name):
        payload = json.dumps({"u": name, "iat": int(time.time())})
        return (
            sessions._b64url(payload.encode())
            + "."
            + sessions._sign(payload, settings.session_secret)
        )

    assert read(cookie.value) == settings.admin_username
    assert read(cookie.value + "x") is None
    assert read(legacy(settings.admin_username)) == settings.admin_username
    assert read(legacy("other")) is None


def test_browser_binding_for_parallel_logins(db, settings, monkeypatch):
    settings.google_oidc_enabled = True
    monkeypatch.setattr(external_auth, "authorization_url", lambda *args: "https://example.test/")

    def start(previous):
        return external_auth.start_transaction(
            db,
            provider="google",
            purpose="login",
            portal="employee",
            return_path=None,
            browser_secret=previous,
            settings=settings,
        )

    def consume(tx, cookie):
        return external_auth.consume_transaction(
            db, provider="google", state=tx.state, browser_secret=cookie, settings=settings
        )

    supplied = secrets.token_urlsafe(32)
    assert external_auth.matches_browser(
        hashlib.sha256(supplied.encode()).hexdigest(), supplied, settings
    )
    first = start(supplied)
    second = start(first.browser_cookie)
    assert first.browser_cookie != supplied
    assert first.browser_cookie == second.browser_cookie
    assert first.transaction.browser_hash != first.browser_cookie
    with pytest.raises(external_auth.ExternalAuthError, match="browser_binding_failed"):
        consume(first, supplied)
    assert consume(first, second.browser_cookie).id == first.transaction.id
    assert consume(second, first.browser_cookie).id == second.transaction.id
    with pytest.raises(external_auth.ExternalAuthError, match="callback_replayed"):
        consume(second, second.browser_cookie)
    assert (
        oauth_browser_cookie(first.browser_cookie, secret=secrets.token_urlsafe(32), ttl=60)
        != first.browser_cookie
    )
    later = time.time() + 3600
    monkeypatch.setattr(time, "time", lambda: later)
    assert (
        oauth_browser_cookie(first.browser_cookie, secret=settings.session_secret, ttl=60)
        != first.browser_cookie
    )


def test_apple_key_restricted_to_regular_file(settings, tmp_path, monkeypatch):
    path = tmp_path / "key.p8"
    monkeypatch.setattr(external_auth, "APPLE_KEY_PATH", str(path))
    settings.apple_signin_enabled = True
    settings.apple_private_key_path = str(tmp_path / "other.p8")
    with pytest.raises(external_auth.ExternalAuthError, match="provider_invalid_configuration"):
        external_auth._apple_client_secret(settings)
    settings.apple_private_key_path = str(path)
    other = tmp_path / "other.p8"
    other.write_text("fixture")
    path.symlink_to(other)
    monkeypatch.setattr(external_auth.jwt, "encode", lambda *args, **kwargs: "issued")
    with pytest.raises(external_auth.ExternalAuthError, match="provider_invalid_configuration"):
        external_auth._apple_client_secret(settings)
    path.unlink()
    path.write_text("fixture")
    assert external_auth._apple_client_secret(settings) == "issued"


def test_oauth_start_and_cancel_cookie_contract(monkeypatch):
    from contextlib import closing
    from http.cookies import SimpleCookie
    from urllib.parse import parse_qs, urlsplit

    from app.api.v1.external_auth import BROWSER_COOKIE
    from app.config import get_settings
    from tests.test_admin_auth import _build_client

    with closing(_build_client()) as client:
        cfg = client.app.dependency_overrides[get_settings]()
        cfg.google_oidc_enabled = True
        monkeypatch.setattr(
            external_auth,
            "authorization_url",
            lambda provider, state, *args: f"https://example.test/?state={state}",
        )
        supplied = secrets.token_urlsafe(32)
        response = client.get(
            "/api/v1/auth/employee/google/start",
            headers={"cookie": f"{BROWSER_COOKIE}={supplied}"},
            follow_redirects=False,
        )
        assert response.status_code in {302, 303, 307}
        cookie = SimpleCookie(response.headers["set-cookie"])[BROWSER_COOKIE]
        assert cookie.value != supplied
        assert cookie["httponly"] and cookie["secure"] and cookie["samesite"] == "none"
        assert cookie["path"] == "/api/v1/auth"
        state = parse_qs(urlsplit(response.headers["location"]).query)["state"][0]
        result = client.get(
            "/api/v1/auth/google/callback",
            params={"state": state, "error": "access_denied"},
            follow_redirects=False,
        )
        assert result.status_code == 303
        assert "provider_cancelled" in result.headers["location"]


def test_pending_result_migration(db, settings, monkeypatch):
    settings.google_oidc_enabled = True
    monkeypatch.setattr(external_auth, "authorization_url", lambda *args: "https://example.test/")
    tx = external_auth.start_transaction(
        db,
        provider="google",
        purpose="login",
        portal="employee",
        return_path=None,
        browser_secret=None,
        settings=settings,
    ).transaction
    value = secrets.token_urlsafe(32)
    tx.result_payload = "enc:v1:fixture"
    db.commit()
    assert upgrade_envelopes(db, settings, read_legacy=lambda *args, **kwargs: value) == 1
    db.commit()
    assert decrypt_secret(tx.result_payload, secret=settings.session_secret) == value
