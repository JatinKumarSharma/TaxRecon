"""SSRF guard tests for local and custom model base URLs (plan 05 P2-04)."""

from __future__ import annotations

import pytest

from taxrecon.llm.ssrf import (
    HostResolver,
    SSRFError,
    is_forbidden_address,
    is_non_public_address,
    resolve_host,
    validate_ollama_base_url,
    validate_openai_compat_base_url,
)


def _resolver(mapping: dict[str, list[str]]) -> HostResolver:
    def resolve(host: str, port: int) -> list[str]:
        _ = port
        if host not in mapping:
            raise OSError(f"unknown host {host}")
        return mapping[host]

    return resolve


def test_openai_compat_allows_loopback_and_private_in_self_host() -> None:
    assert (
        validate_openai_compat_base_url("http://127.0.0.1:1234/v1/") == "http://127.0.0.1:1234/v1"
    )
    assert validate_openai_compat_base_url("http://[::1]:8080/v1") == "http://[::1]:8080/v1"
    resolver = _resolver({"localhost": ["127.0.0.1"], "gateway.internal": ["10.2.3.4"]})
    assert (
        validate_openai_compat_base_url("http://localhost:1234/v1", resolver=resolver)
        == "http://localhost:1234/v1"
    )
    assert (
        validate_openai_compat_base_url("http://gateway.internal:8000/v1", resolver=resolver)
        == "http://gateway.internal:8000/v1"
    )
    assert (
        validate_openai_compat_base_url("http://192.168.1.20:8000/v1")
        == "http://192.168.1.20:8000/v1"
    )


def test_openai_compat_rejects_hosted_mode_even_for_loopback() -> None:
    with pytest.raises(SSRFError) as raised:
        validate_openai_compat_base_url("http://127.0.0.1:1234/v1", edition="hosted")
    assert raised.value.reason == "hosted_mode"
    assert "self-host" in str(raised.value)


def test_openai_compat_rejects_public_unless_allowlisted() -> None:
    with pytest.raises(SSRFError) as raised:
        validate_openai_compat_base_url("http://8.8.8.8:8000/v1")
    assert raised.value.reason == "public_address"
    assert (
        validate_openai_compat_base_url("http://8.8.8.8:8000/v1", allowlist=("8.8.8.8",))
        == "http://8.8.8.8:8000/v1"
    )
    resolver = _resolver({"api.vendor.test": ["93.184.216.34"]})
    with pytest.raises(SSRFError) as raised:
        validate_openai_compat_base_url("https://api.vendor.test/v1", resolver=resolver)
    assert raised.value.reason == "public_address"
    assert (
        validate_openai_compat_base_url(
            "https://api.vendor.test/v1",
            allowlist=("93.184.216.0/24",),
            resolver=resolver,
        )
        == "https://api.vendor.test/v1"
    )
    assert (
        validate_openai_compat_base_url(
            "http://[::ffff:8.8.8.8]:8000/v1",
            allowlist=("8.8.8.8",),
        )
        == "http://[::ffff:8.8.8.8]:8000/v1"
    )


def test_openai_compat_rejects_mixed_public_and_private_answers() -> None:
    resolver = _resolver({"gateway.test": ["10.0.0.5", "8.8.8.8"]})
    with pytest.raises(SSRFError) as raised:
        validate_openai_compat_base_url("http://gateway.test:8000/v1", resolver=resolver)
    assert raised.value.reason == "public_address"


def test_forbidden_addresses_are_never_allowed() -> None:
    for url in (
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0:8000/v1",
        "http://224.0.0.1:8000/v1",
    ):
        with pytest.raises(SSRFError) as raised:
            validate_openai_compat_base_url(url, allowlist=("169.254.169.254", "0.0.0.0"))
        assert raised.value.reason == "forbidden_address"
    with pytest.raises(SSRFError) as raised:
        validate_openai_compat_base_url(
            "http://host.test:8000/v1", resolver=_resolver({"host.test": ["169.254.169.254"]})
        )
    assert raised.value.reason == "forbidden_address"


def test_malformed_urls_are_rejected() -> None:
    cases = {
        "": "invalid_url",
        "   ": "invalid_url",
        "file:///etc/passwd": "invalid_scheme",
        "ftp://127.0.0.1/v1": "invalid_scheme",
        "http://user:pass@127.0.0.1:1234/v1": "credentials",
        "http://127.0.0.1:1234/v1?api_key=x": "query",
        "http://127.0.0.1:1234/v1#frag": "fragment",
        "http://127.0.0.1:99999/v1": "invalid_port",
        "http://127.0.0.1:abc/v1": "invalid_port",
        "http://127.0.0.1:0/v1": "invalid_port",
        "http://[::1/v1": "invalid_url",
        "http:///v1": "missing_host",
        "http://127.0.0.1:1234/v1 with space": "invalid_url",
    }
    for url, reason in cases.items():
        with pytest.raises(SSRFError) as raised:
            validate_openai_compat_base_url(url)
        assert raised.value.reason == reason, url


def test_unresolvable_and_invalid_allowlist_are_rejected() -> None:
    with pytest.raises(SSRFError) as raised:
        validate_openai_compat_base_url("http://missing.test:1234/v1", resolver=_resolver({}))
    assert raised.value.reason == "unresolved_host"
    with pytest.raises(SSRFError) as raised:
        validate_openai_compat_base_url("http://127.0.0.1:1234/v1", allowlist=("not-an-ip",))
    assert raised.value.reason == "invalid_allowlist"
    with pytest.raises(SSRFError) as raised:
        resolve_host("missing.test", 80, resolver=lambda host, port: [])
    assert raised.value.reason == "unresolved_host"


def test_address_classification_helpers() -> None:
    assert is_non_public_address(resolve_host("127.0.0.1", 80)[0])
    assert is_non_public_address(resolve_host("10.0.0.5", 80)[0])
    assert not is_non_public_address(resolve_host("8.8.8.8", 80)[0])
    assert is_forbidden_address(resolve_host("169.254.169.254", 80)[0])
    assert is_forbidden_address(resolve_host("::1", 80)[0]) is False


def test_ollama_allows_loopback_docker_gateway_and_explicit_local_hosts() -> None:
    assert validate_ollama_base_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    resolver = _resolver(
        {
            "localhost": ["127.0.0.1"],
            "host.docker.internal": ["192.168.65.254"],
            "ollama": ["172.18.0.2"],
        }
    )
    assert (
        validate_ollama_base_url("http://localhost:11434", resolver=resolver)
        == "http://localhost:11434"
    )
    assert (
        validate_ollama_base_url("http://host.docker.internal:11434", resolver=resolver)
        == "http://host.docker.internal:11434"
    )
    with pytest.raises(SSRFError) as raised:
        validate_ollama_base_url("http://ollama:11434", resolver=resolver)
    assert raised.value.reason == "not_loopback"
    assert (
        validate_ollama_base_url(
            "http://ollama:11434", allowed_hosts=("ollama",), resolver=resolver
        )
        == "http://ollama:11434"
    )


def test_ollama_rejects_public_hosts_and_hosted_mode() -> None:
    resolver = _resolver(
        {
            "localhost": ["127.0.0.1"],
            "host.docker.internal": ["8.8.8.8"],
            "loopback.test": ["127.0.0.1"],
            "ollama": ["8.8.8.8"],
        }
    )
    with pytest.raises(SSRFError) as raised:
        validate_ollama_base_url("http://127.0.0.1:11434", edition="hosted")
    assert raised.value.reason == "hosted_mode"
    for url, allowed in (
        ("http://8.8.8.8:11434", ()),
        ("http://192.168.1.5:11434", ()),
        ("http://api.example.com:11434", ()),
        ("http://loopback.test:11434", ()),
    ):
        with pytest.raises(SSRFError) as raised:
            validate_ollama_base_url(url, allowed_hosts=allowed, resolver=resolver)
        assert raised.value.reason == "not_loopback"
    with pytest.raises(SSRFError) as raised:
        validate_ollama_base_url("http://host.docker.internal:11434", resolver=resolver)
    assert raised.value.reason == "public_address"
    with pytest.raises(SSRFError) as raised:
        validate_ollama_base_url(
            "http://ollama:11434", allowed_hosts=("ollama",), resolver=resolver
        )
    assert raised.value.reason == "public_address"
    with pytest.raises(SSRFError) as raised:
        validate_ollama_base_url(
            "http://localhost:11434", resolver=_resolver({"localhost": ["169.254.1.1"]})
        )
    assert raised.value.reason == "forbidden_address"
    with pytest.raises(SSRFError) as raised:
        validate_ollama_base_url(
            "http://localhost:11434", resolver=_resolver({"localhost": ["8.8.8.8"]})
        )
    assert raised.value.reason == "not_loopback"
