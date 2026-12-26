from __future__ import annotations

import base64
import secrets

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, hmac
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_PREFIX = "enc:v2:"
_SALT_BYTES = 16


def _fernet(secret: str, salt: bytes) -> Fernet:
    key = Argon2id(salt=salt, length=32, iterations=3, lanes=4, memory_cost=64 * 1024)
    return Fernet(base64.urlsafe_b64encode(key.derive(secret.encode())))


def encrypt_secret(value: str, *, secret: str) -> str:
    salt = secrets.token_bytes(_SALT_BYTES)
    token = _fernet(secret, salt).encrypt(value.encode())
    return _PREFIX + base64.urlsafe_b64encode(salt + token).decode("ascii")


def decrypt_secret(value: str | None, *, secret: str) -> str | None:
    if not value:
        return None
    try:
        if value.startswith(_PREFIX):
            raw = base64.b64decode(value[len(_PREFIX) :], altchars=b"-_", validate=True)
            return _fernet(secret, raw[:_SALT_BYTES]).decrypt(raw[_SALT_BYTES:]).decode()
    except (InvalidToken, ValueError):
        pass
    raise ValueError("Neplatný šifrovaný údaj.")


def _browser_key(secret: str, purpose: bytes) -> bytes:
    kdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"dagmar/oauth/v2/" + purpose)
    return kdf.derive(secret.encode())


def browser_binding(cookie: str, *, secret: str) -> str:
    mac = hmac.HMAC(_browser_key(secret, b"binding"), hashes.SHA256())
    mac.update(cookie.encode())
    return mac.finalize().hex()


def oauth_browser_cookie(previous: str | None, *, secret: str, ttl: int) -> str:
    """Keep simultaneous logins bound to the same authenticated browser cookie."""
    cipher = Fernet(base64.urlsafe_b64encode(_browser_key(secret, b"cookie")))
    if previous:
        try:
            raw = base64.b64decode(previous, altchars=b"-_", validate=True)
            if base64.urlsafe_b64encode(raw).decode("ascii") != previous:
                raise InvalidToken
            cipher.decrypt(previous, ttl=ttl)
            return previous
        except (InvalidToken, ValueError):
            pass
    return cipher.encrypt(secrets.token_bytes(32)).decode("ascii")
