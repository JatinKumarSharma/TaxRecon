"""SSRF guard for user-supplied model base URLs (plan 05 11.5, P2-04).

Local runtimes and custom OpenAI-compatible gateways take a base URL from the
operator. The guard validates that URL before an adapter is constructed so a
user-supplied value can never make TaxRecon call an arbitrary internet host:

* only ``http``/``https`` URLs without embedded credentials, query strings or
  fragments are accepted;
* hostnames are resolved and every resolved address is checked;
* a custom OpenAI-compatible base URL is only accepted in self-host mode and
  must resolve to a non-public (private or loopback) address, or an address
  explicitly allow-listed by the owner;
* link-local (cloud metadata), multicast, reserved and unspecified addresses
  are always rejected, even when an allow-list is supplied;
* Ollama base URLs must use ``localhost``/loopback or an explicitly allowed
  local hostname such as ``host.docker.internal`` (Docker service names can be
  passed in ``allowed_hosts`` by the deployment configuration).

Resolution is injectable so tests stay offline and DNS-rebinding-sensitive
hosts can be exercised deterministically.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Iterable, Sequence
from urllib.parse import SplitResult, urlsplit

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
HostResolver = Callable[[str, int], Sequence[str]]

SELF_HOST_EDITIONS = frozenset({"self_host", "selfhost"})
LOOPBACK_HOSTS = frozenset({"localhost"})
DOCKER_HOST_GATEWAY = "host.docker.internal"


class SSRFError(ValueError):
    """Raised when a base URL fails the outbound-request guard."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _parse_ip(value: str) -> IPAddress | None:
    text = value.strip()
    if not text:
        return None
    if "%" in text:
        return None
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _parse_url(base_url: str) -> tuple[SplitResult, str, int]:
    if not isinstance(base_url, str) or not base_url.strip():
        raise SSRFError("invalid_url", "base URL is empty")
    raw = base_url.strip()
    if any(ord(char) <= 0x20 or char == "\\" for char in raw):
        raise SSRFError("invalid_url", "base URL contains whitespace or control characters")
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname
    except ValueError:
        raise SSRFError("invalid_url", "base URL is malformed") from None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise SSRFError("invalid_scheme", "base URL must use http or https")
    if parsed.username is not None or parsed.password is not None:
        raise SSRFError("credentials", "base URL must not contain embedded credentials")
    if parsed.query:
        raise SSRFError("query", "base URL must not contain a query string")
    if parsed.fragment:
        raise SSRFError("fragment", "base URL must not contain a fragment")
    if not host:
        raise SSRFError("missing_host", "base URL has no host")
    if "%" in host:
        raise SSRFError("invalid_host", "base URL host must not contain a zone identifier")
    try:
        port = parsed.port
    except ValueError:
        raise SSRFError("invalid_port", "base URL has an invalid port") from None
    if port is None:
        port = 443 if scheme == "https" else 80
    if not 1 <= port <= 65535:
        raise SSRFError("invalid_port", "base URL port is out of range")
    return parsed, host.lower().rstrip("."), port


def default_resolver(host: str, port: int) -> tuple[str, ...]:
    """Resolve a hostname to its IP address strings (fails closed)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise SSRFError("unresolved_host", f"could not resolve host {host!r}") from None
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        address = str(sockaddr[0])
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise SSRFError("unresolved_host", f"could not resolve host {host!r}")
    return tuple(addresses)


def resolve_host(
    host: str,
    port: int,
    *,
    resolver: HostResolver | None = None,
) -> tuple[IPAddress, ...]:
    """Return every IP address for ``host``; literals bypass DNS."""
    literal = _parse_ip(host)
    if literal is not None:
        return (literal,)
    resolve = resolver or default_resolver
    try:
        raw_addresses = resolve(host, port)
    except SSRFError:
        raise
    except Exception:
        raise SSRFError("unresolved_host", f"could not resolve host {host!r}") from None
    addresses: list[IPAddress] = []
    for raw in raw_addresses:
        address = _parse_ip(str(raw).split("%", 1)[0])
        if address is None:
            raise SSRFError("unresolved_host", f"host {host!r} resolved to an invalid address")
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise SSRFError("unresolved_host", f"could not resolve host {host!r}")
    return tuple(addresses)


def _unwrap(address: IPAddress) -> IPAddress:
    mapped = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
    return mapped if mapped is not None else address


def is_loopback_address(address: IPAddress) -> bool:
    return _unwrap(address).is_loopback


def is_forbidden_address(address: IPAddress) -> bool:
    """Link-local, multicast, unspecified and reserved ranges are never allowed."""
    unwrapped = _unwrap(address)
    if unwrapped.is_loopback:
        return False
    return bool(
        unwrapped.is_link_local
        or unwrapped.is_multicast
        or unwrapped.is_unspecified
        or unwrapped.is_reserved
        or (isinstance(unwrapped, ipaddress.IPv6Address) and unwrapped.is_site_local)
    )


def is_non_public_address(address: IPAddress) -> bool:
    """True for loopback and private addresses safe for a self-hosted runtime."""
    unwrapped = _unwrap(address)
    if is_forbidden_address(unwrapped):
        return False
    if unwrapped.is_loopback:
        return True
    return bool(unwrapped.is_private)


def _parse_allowlist(entries: Iterable[str]) -> tuple[IPNetwork, ...]:
    networks: list[IPNetwork] = []
    for raw in entries:
        if not isinstance(raw, str) or not raw.strip():
            raise SSRFError("invalid_allowlist", "allow-list entries must be IPs or CIDR ranges")
        try:
            networks.append(ipaddress.ip_network(raw.strip(), strict=False))
        except ValueError:
            raise SSRFError(
                "invalid_allowlist", f"allow-list entry {raw!r} is not an IP or CIDR range"
            ) from None
    return tuple(networks)


def _is_allowlisted(address: IPAddress, networks: Sequence[IPNetwork]) -> bool:
    candidates = (address, _unwrap(address))
    return any(
        candidate.version == network.version and candidate in network
        for candidate in candidates
        for network in networks
    )


def _require_self_host(edition: str) -> None:
    if edition not in SELF_HOST_EDITIONS:
        raise SSRFError(
            "hosted_mode",
            "custom and local model base URLs are only allowed in self-host mode",
        )


def validate_openai_compat_base_url(
    base_url: str,
    *,
    edition: str = "self_host",
    allowlist: Iterable[str] = (),
    resolver: HostResolver | None = None,
) -> str:
    """Validate a custom OpenAI-compatible base URL and return it normalised."""
    _require_self_host(edition)
    parsed, host, port = _parse_url(base_url)
    addresses = resolve_host(host, port, resolver=resolver)
    allowed = _parse_allowlist(allowlist)
    for address in addresses:
        if is_forbidden_address(address):
            raise SSRFError(
                "forbidden_address",
                f"base URL host {host!r} resolves to a forbidden address ({address})",
            )
        if _is_allowlisted(address, allowed):
            continue
        if is_non_public_address(address):
            continue
        raise SSRFError(
            "public_address",
            f"base URL host {host!r} resolves to a public address ({address}); "
            "add it to the allow-list only if the owner trusts it",
        )
    return parsed.geturl().rstrip("/")


def validate_ollama_base_url(
    base_url: str,
    *,
    edition: str = "self_host",
    allowed_hosts: Iterable[str] = (),
    resolver: HostResolver | None = None,
) -> str:
    """Validate an Ollama base URL: loopback, host.docker.internal or an allowed local host."""
    _require_self_host(edition)
    parsed, host, port = _parse_url(base_url)
    extra_hosts = {
        str(entry).strip().lower().rstrip(".") for entry in allowed_hosts if str(entry).strip()
    }
    literal = _parse_ip(host)
    loopback_host = (
        host in LOOPBACK_HOSTS
        or host.endswith(".localhost")
        or (literal is not None and is_loopback_address(literal))
    )
    trusted_host = host == DOCKER_HOST_GATEWAY or host in extra_hosts
    if not loopback_host and not trusted_host:
        raise SSRFError(
            "not_loopback",
            "Ollama base URL must use localhost/loopback or host.docker.internal",
        )
    addresses = resolve_host(host, port, resolver=resolver)
    for address in addresses:
        if is_forbidden_address(address):
            raise SSRFError(
                "forbidden_address",
                f"Ollama host {host!r} resolves to a forbidden address ({address})",
            )
        if loopback_host and not is_loopback_address(address):
            raise SSRFError(
                "not_loopback",
                f"Ollama host {host!r} no longer resolves to loopback ({address})",
            )
        if trusted_host and not is_non_public_address(address):
            raise SSRFError(
                "public_address",
                f"Ollama host {host!r} resolves to a public address ({address})",
            )
    return parsed.geturl().rstrip("/")


__all__ = [
    "DOCKER_HOST_GATEWAY",
    "HostResolver",
    "SSRFError",
    "default_resolver",
    "is_forbidden_address",
    "is_loopback_address",
    "is_non_public_address",
    "resolve_host",
    "validate_ollama_base_url",
    "validate_openai_compat_base_url",
]
