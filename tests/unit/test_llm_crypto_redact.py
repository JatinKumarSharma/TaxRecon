"""Tests for provider-key encryption, key hints and secret redaction (P2-02)."""

from __future__ import annotations

import base64
import json
import logging

import pytest

from taxrecon.llm.base import LLMError
from taxrecon.llm.crypto import (
    TOKEN_PREFIX,
    CryptoError,
    decrypt_secret,
    encrypt_secret,
    encrypt_with_hint,
    generate_secret_key,
    is_strong_secret_key,
    key_hint,
)
from taxrecon.llm.redact import (
    REDACTED,
    SecretRedactor,
    redact,
    redact_error,
    redact_headers,
    redact_text,
    register_secret,
)
from taxrecon.obs.logging import JsonFormatter


def _key() -> str:
    return generate_secret_key()


def test_generate_secret_key_is_base64_32_bytes() -> None:
    key = _key()
    assert is_strong_secret_key(key)
    assert len(base64.b64decode(key)) == 32
    assert key != _key()


def test_encrypt_decrypt_round_trip() -> None:
    master = _key()
    provider_key = "gsk_live_example_provider_key_7f2a"
    token = encrypt_secret(provider_key, master)
    assert token.startswith(TOKEN_PREFIX)
    assert provider_key not in token
    assert decrypt_secret(token, master) == provider_key


def test_encryption_uses_fresh_nonce() -> None:
    master = _key()
    first = encrypt_secret("same-provider-key", master)
    second = encrypt_secret("same-provider-key", master)
    assert first != second
    assert decrypt_secret(first, master) == decrypt_secret(second, master)


def test_round_trip_uses_secret_key_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    master = _key()
    monkeypatch.setenv("TAXRECON_SECRET_KEY", master)
    token = encrypt_secret("sk-env-resolved-key-1234")
    assert decrypt_secret(token) == "sk-env-resolved-key-1234"


def test_wrong_key_fails_cleanly() -> None:
    token = encrypt_secret("sk-super-secret-provider-key", _key())
    wrong = _key()
    with pytest.raises(CryptoError) as raised:
        decrypt_secret(token, wrong)
    err = raised.value
    assert err.code == "decrypt_failed"
    assert wrong not in str(err)
    assert "super-secret" not in str(err)
    assert token not in str(err)


def test_tampered_ciphertext_fails_cleanly() -> None:
    master = _key()
    token = encrypt_secret("sk-tamper-check-provider-key", master)
    raw = bytearray(base64.urlsafe_b64decode(token[len(TOKEN_PREFIX) :]))
    raw[-1] ^= 0x01
    tampered = TOKEN_PREFIX + base64.urlsafe_b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(CryptoError) as raised:
        decrypt_secret(tampered, master)
    assert raised.value.code == "decrypt_failed"


@pytest.mark.parametrize(
    "bad_token",
    ["", "not-a-token", "v2.bogus", "v1.", "v1.!!!not-base64!!!", "v1.YWJj"],
)
def test_malformed_token_is_rejected(bad_token: str) -> None:
    with pytest.raises(CryptoError) as raised:
        decrypt_secret(bad_token, _key())
    assert raised.value.code == "invalid_token"


def test_empty_master_key_is_rejected() -> None:
    with pytest.raises(CryptoError) as raised:
        encrypt_secret("sk-x", "   ")
    assert raised.value.code == "invalid_master_key"


def test_bytes_master_key_must_be_32_bytes() -> None:
    master = bytes(range(32))
    token = encrypt_secret("sk-bytes-key-secret", master)
    assert decrypt_secret(token, master) == "sk-bytes-key-secret"
    with pytest.raises(CryptoError) as raised:
        decrypt_secret(token, b"short")
    assert raised.value.code == "invalid_master_key"


def test_dev_secret_is_derived_but_wrong_secret_still_fails() -> None:
    token = encrypt_secret("sk-dev-roundtrip-key", "dev-only-change-me")
    assert decrypt_secret(token, "dev-only-change-me") == "sk-dev-roundtrip-key"
    with pytest.raises(CryptoError) as raised:
        decrypt_secret(token, "other-dev-secret")
    assert raised.value.code == "decrypt_failed"
    assert not is_strong_secret_key("dev-only-change-me")


def test_key_hint_shows_only_last_four() -> None:
    key = "sk-proj-secret-prefix-7f2a"
    hint = key_hint(key)
    assert hint == "\u20267f2a"
    assert hint.endswith(key[-4:])
    assert "sk-proj" not in hint
    assert "secret" not in hint
    assert len(hint) == 5


def test_key_hint_hides_short_empty_and_strips_whitespace() -> None:
    assert key_hint("  sk-abcdefgh1234wxyz  ") == "\u2026wxyz"
    assert key_hint("short") == "\u2026"
    with pytest.raises(ValueError):
        key_hint("   ")
    with pytest.raises(TypeError):
        key_hint(123)  # type: ignore[arg-type]


def test_encrypt_with_hint() -> None:
    master = _key()
    key = "gsk_encrypt_with_hint_abcd"
    token, hint = encrypt_with_hint(key, master)
    assert decrypt_secret(token, master) == key
    assert hint == "\u2026abcd"
    with pytest.raises(ValueError):
        encrypt_with_hint("  ", master)


def test_redact_text_replaces_configured_secret_longest_first() -> None:
    short = "sk-short-secret"
    long = "sk-short-secret-extended"
    text = f"primary={long} fallback={short} repeat={long}"
    out = redact_text(text, [short, long])
    assert long not in out
    assert short not in out
    assert out == f"primary={REDACTED} fallback={REDACTED} repeat={REDACTED}"


def test_redact_text_masks_common_key_shapes_without_registration() -> None:
    cases = [
        "upstream said key gsk_abcdefgh12345678 rejected",
        "Authorization: Bearer abcdefghijklmnop.qrstuvwx",
        "leaked sk-proj-abcdefgh1234567890 here",
        "hf_abcdefghijklmnopqrstuvwxyz123456",
        "key=AIzaSyA1234567890abcdefghijklmnopqrst",
        "retry url https://x.test/v1?api_key=supersecret123&model=x",
        'body {"api_key": "supersecret123", "ok": true}',
        "password=hunter2 token:abc123",
    ]
    for text in cases:
        out = redact_text(text)
        for leaked in (
            "gsk_abcdefgh12345678",
            "abcdefghijklmnop.qrstuvwx",
            "sk-proj-abcdefgh1234567890",
            "hf_abcdefghijklmnopqrstuvwxyz123456",
            "AIzaSyA1234567890abcdefghijklmnopqrst",
            "supersecret123",
            "hunter2",
            "abc123",
        ):
            assert leaked not in out, (text, leaked, out)
        assert REDACTED in out


def test_redact_text_leaves_ordinary_text_alone() -> None:
    text = "GSTR-2B supplier mismatch on invoice INV-001 for 1,234.50"
    assert redact_text(text) == text


def test_redact_recursively_scrubs_values_and_secret_fields() -> None:
    key = "gsk_nested_provider_key_1234"
    payload = {
        "authorization": "Bearer x",
        "api_key": "sk-123",
        "message": f"provider rejected {key}",
        "nested": {"PASSWORD": "hush", "ok": 1, "list": [{"token": "t"}, key]},
        "bare": f"Bearer {key}",
    }
    out = redact(payload, [key])
    assert out == {
        "authorization": REDACTED,
        "api_key": REDACTED,
        "message": f"provider rejected {REDACTED}",
        "nested": {
            "PASSWORD": REDACTED,
            "ok": 1,
            "list": [{"token": REDACTED}, REDACTED],
        },
        "bare": f"Bearer {REDACTED}",
    }
    dumped = json.dumps(out)
    for leaked in ("Bearer x", "sk-123", "hush", key):
        assert leaked not in dumped


def test_redact_headers_masks_credentials_and_scrubs_other_values() -> None:
    key = "gsk_header_provider_key_5678"
    headers = {
        "Authorization": f"Bearer {key}",
        "X-Api-Key": "secret",
        "Cookie": "session=abc",
        "Content-Type": "application/json",
        "X-Reflected": f"upstream echoed {key}",
    }
    out = redact_headers(headers, [key])
    assert out["Authorization"] == REDACTED
    assert out["X-Api-Key"] == REDACTED
    assert out["Cookie"] == REDACTED
    assert out["Content-Type"] == "application/json"
    assert key not in out["X-Reflected"]
    assert out["X-Reflected"] == f"upstream echoed {REDACTED}"


def test_redact_error_and_redactor_scrub_keys() -> None:
    key = "gsk_error_provider_key_9012"
    err = LLMError("invalid_key", f"upstream rejected key {key}", retryable=False)
    redactor = SecretRedactor([key])
    text = redact_error(err, [key])
    assert key not in text
    assert "LLMError" in text
    assert redactor.error(err) == text
    assert redactor.text(f"echo {key}") == f"echo {REDACTED}"
    assert redactor.value({"detail": key}) == {"detail": REDACTED}
    assert redactor.headers({"Authorization": key}) == {"Authorization": REDACTED}


def test_registered_secret_is_scrubbed_everywhere() -> None:
    key = "gsk_runtime_registered_key_2468"
    register_secret(key)
    assert key not in redact_text(f"failed with {key}")
    assert key not in redact_error(RuntimeError(f"boom {key}"))
    redactor = SecretRedactor()
    redactor.register("another-runtime-secret-1357")
    assert "another-runtime-secret-1357" not in redactor.text("echo another-runtime-secret-1357")


def test_captured_logs_and_errors_contain_no_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    master = _key()
    provider_key = "gsk_captured_log_provider_key_4321"
    monkeypatch.setenv("TAXRECON_SECRET_KEY", master)
    register_secret(provider_key)

    record = logging.LogRecord(
        "taxrecon.test",
        logging.ERROR,
        __file__,
        1,
        f"call failed with key {provider_key} and master {master}",
        None,
        None,
    )
    record.ctx = {  # type: ignore[attr-defined]
        "provider": "groq",
        "api_key": provider_key,
        "detail": f"upstream echoed {provider_key}",
    }
    formatted = JsonFormatter().format(record)
    parsed = json.loads(formatted)
    assert parsed["api_key"] == REDACTED
    assert provider_key not in formatted
    assert master not in formatted
    assert provider_key not in parsed["message"]
    assert master not in parsed["message"]
    assert parsed["message"].count(REDACTED) == 2

    try:
        raise LLMError("invalid_key", f"provider rejected {provider_key}")
    except LLMError as exc:
        error_text = SecretRedactor([provider_key]).error(exc)
    assert provider_key not in error_text
    assert REDACTED in error_text
