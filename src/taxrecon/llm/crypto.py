"""Authenticated encryption for provider API keys (plan 05 P2-02, doc 03 7).

Provider keys are encrypted at rest with AES-256-GCM under the master secret
in ``TAXRECON_SECRET_KEY`` (32 random bytes, base64). The stored value is a
versioned, URL-safe base64 token holding the 12-byte nonce followed by the
ciphertext and GCM tag. The token is bound to a fixed AAD, so it cannot be
replayed in another context.

For local development the configured default (``dev-only-change-me``) is not
32 random bytes; such arbitrary non-empty secrets are domain-separated into a
32-byte key with HMAC-SHA256. Production configuration checks (plan 15.1)
require the 32-byte base64 form. Losing the master key makes stored provider
keys unrecoverable, and a wrong key fails closed with :class:`CryptoError`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

TOKEN_PREFIX = "v1."
_NONCE_LEN = 12
_TAG_LEN = 16
_KEY_LEN = 32
_AAD = b"taxrecon:provider-key:v1"
_KDF_DOMAIN = b"taxrecon:master-key:v1"


class CryptoError(Exception):
    """A provider-key encryption or decryption failure.

    Messages never include the master key, a provider key or ciphertext.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def generate_secret_key() -> str:
    """Return a fresh 32-byte base64 master key for ``TAXRECON_SECRET_KEY``."""
    return base64.b64encode(os.urandom(_KEY_LEN)).decode("ascii")


def is_strong_secret_key(secret: str) -> bool:
    """True when ``secret`` is a base64-encoded 32-byte master key."""
    if not isinstance(secret, str):
        return False
    try:
        raw = base64.b64decode(secret.strip().encode("ascii"), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return False
    return len(raw) == _KEY_LEN


def _resolve_secret(secret_key: str | bytes | None) -> str | bytes:
    if secret_key is not None:
        return secret_key
    env = os.environ.get("TAXRECON_SECRET_KEY")
    if env is not None:
        return env
    from taxrecon.config import get_settings

    return get_settings().secret_key


def _master_key(secret_key: str | bytes | None) -> bytes:
    secret = _resolve_secret(secret_key)
    if isinstance(secret, bytes):
        if len(secret) != _KEY_LEN:
            raise CryptoError(
                "invalid_master_key",
                f"master key bytes must be exactly {_KEY_LEN} bytes",
            )
        return secret
    cleaned = secret.strip()
    if not cleaned:
        raise CryptoError("invalid_master_key", "master key is not configured")
    try:
        raw = base64.b64decode(cleaned.encode("ascii"), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        raw = b""
    if len(raw) == _KEY_LEN:
        return raw
    # Development / legacy secret that is not a 32-byte base64 key: derive a
    # fixed-length AES key with a domain-separated HMAC so wrong keys still
    # fail authentication cleanly.
    return hmac.new(_KDF_DOMAIN, cleaned.encode("utf-8"), hashlib.sha256).digest()


def encrypt_secret(plaintext: str, secret_key: str | bytes | None = None) -> str:
    """Encrypt ``plaintext`` with AES-256-GCM and return a versioned token."""
    if not isinstance(plaintext, str):
        raise TypeError("plaintext must be a string")
    key = _master_key(secret_key)
    nonce = os.urandom(_NONCE_LEN)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), _AAD)
    payload = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
    return TOKEN_PREFIX + payload


def decrypt_secret(token: str, secret_key: str | bytes | None = None) -> str:
    """Decrypt a token produced by :func:`encrypt_secret`.

    Raises :class:`CryptoError` with code ``invalid_token`` for malformed
    tokens and ``decrypt_failed`` when the master key is wrong or the
    ciphertext was tampered with. No secret material is included in errors.
    """
    key = _master_key(secret_key)
    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX):
        raise CryptoError("invalid_token", "stored secret is malformed")
    encoded = token[len(TOKEN_PREFIX) :]
    try:
        raw = base64.b64decode(encoded.encode("ascii"), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        raise CryptoError("invalid_token", "stored secret is malformed") from None
    if len(raw) < _NONCE_LEN + _TAG_LEN:
        raise CryptoError("invalid_token", "stored secret is malformed")
    nonce = raw[:_NONCE_LEN]
    ciphertext = raw[_NONCE_LEN:]
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, _AAD)
    except InvalidTag:
        raise CryptoError(
            "decrypt_failed",
            "stored secret could not be decrypted with the current master key",
        ) from None
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError:
        raise CryptoError("decrypt_failed", "stored secret payload is not valid UTF-8") from None


def key_hint(api_key: str) -> str:
    """Return a masked hint showing only the last four characters of a key.

    Short keys (fewer than 8 characters) reveal nothing, so the hint never
    exposes most or all of a short key.
    """
    if not isinstance(api_key, str):
        raise TypeError("api_key must be a string")
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("api_key must not be empty")
    if len(cleaned) < 8:
        return "\u2026"
    return "\u2026" + cleaned[-4:]


def encrypt_with_hint(api_key: str, secret_key: str | bytes | None = None) -> tuple[str, str]:
    """Encrypt a provider key and return ``(ciphertext, key_hint)``."""
    if not api_key.strip():
        raise ValueError("api_key must not be empty")
    return encrypt_secret(api_key, secret_key), key_hint(api_key)


__all__ = [
    "TOKEN_PREFIX",
    "CryptoError",
    "decrypt_secret",
    "encrypt_secret",
    "encrypt_with_hint",
    "generate_secret_key",
    "is_strong_secret_key",
    "key_hint",
]
