"""Fail-closed network egress, pinned-IP transport & SSRF guard for LLM endpoints (ADR-009, ADR-010)."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from app.modules.governance.ports.llm import EgressPolicyViolationError

_CLOUD_PROVIDERS = frozenset({"openai", "anthropic", "google"})
_LOCAL_ONLY_PROVIDERS = frozenset({"local_deterministic"})
_DEFAULT_CLOUD_ENDPOINTS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "google": "https://generativelanguage.googleapis.com",
}


@dataclass(frozen=True)
class ValidatedEndpoint:
    provider: str
    scheme: str
    hostname: str
    port: int
    pinned_ip: str
    base_url: str


def _is_link_local_or_metadata(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and str(ip) in ("169.254.169.254", "100.100.100.200"):
        return True
    return isinstance(ip, ipaddress.IPv6Address) and ip.compressed.lower() == "fd00:ec2::254"


def _is_private_or_loopback(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if _is_link_local_or_metadata(ip):
        return False
    return bool(ip.is_private or ip.is_loopback)


def _resolve_all_ips(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise EgressPolicyViolationError(f"Fail-closed DNS resolution failure for LLM host '{host}'") from exc
    resolved: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        raw_ip = info[4][0]
        # Strip IPv6 zone identifier if present
        ip_obj = ipaddress.ip_address(raw_ip.split("%")[0])
        if ip_obj not in resolved:
            resolved.append(ip_obj)
    if not resolved:
        raise EgressPolicyViolationError(f"No IP resolved for LLM host '{host}'")
    return resolved


def validate_llm_egress(
    *,
    provider: str,
    base_url: str | None,
    egress_policy: str,
    allowed_providers: list[str],
    allowed_endpoints: list[str] | None = None,
) -> ValidatedEndpoint | None:
    """Fail-closed validation of provider & target endpoint against tenant egress policy.

    Returns a `ValidatedEndpoint` with pinned resolved IP so outbound HTTP transports connect directly
    to the validated IP without DNS rebinding, redirects, or ambient proxy hijacking.
    """
    prov = (provider or "").lower().strip()
    if prov not in allowed_providers:
        raise EgressPolicyViolationError(
            f"Provider '{prov}' is not in tenant allowed_providers {allowed_providers}"
        )

    if prov in _LOCAL_ONLY_PROVIDERS:
        return None

    if egress_policy == "private_network_only" and prov in _CLOUD_PROVIDERS:
        raise EgressPolicyViolationError(
            f"Cloud provider '{prov}' blocked by data_egress_policy='private_network_only'"
        )

    effective_url = (base_url or "").strip()
    if prov == "openai_compatible":
        if not effective_url:
            raise EgressPolicyViolationError(
                "openai_compatible provider requires an explicit approved base_url"
            )
    elif not effective_url:
        effective_url = _DEFAULT_CLOUD_ENDPOINTS.get(prov, "")

    if not effective_url:
        raise EgressPolicyViolationError(f"Provider '{prov}' has no approved endpoint URL")

    parsed = urlparse(effective_url)
    if parsed.scheme not in ("http", "https"):
        raise EgressPolicyViolationError(f"Unsupported LLM endpoint scheme: {parsed.scheme}")
    if parsed.username or parsed.password:
        raise EgressPolicyViolationError("Embedded credentials in LLM endpoint URL are forbidden")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise EgressPolicyViolationError("LLM endpoint URL missing hostname")
    port = int(parsed.port or (443 if parsed.scheme == "https" else 80))
    if not (1 <= port <= 65535):
        raise EgressPolicyViolationError(f"Invalid LLM endpoint port: {port}")

    if allowed_endpoints is not None:
        normalized_allow = {u.strip().rstrip("/").lower() for u in allowed_endpoints if u and u.strip()}
        if effective_url.rstrip("/").lower() not in normalized_allow:
            raise EgressPolicyViolationError(
                f"Endpoint '{effective_url}' is not in tenant approved endpoint allowlist"
            )

    # Resolve EVERY IP under BOTH private_network_only AND allow_configured (blocks DNS-based SSRF to metadata!)
    resolved_ips = _resolve_all_ips(host, port)
    for ip in resolved_ips:
        if _is_link_local_or_metadata(ip):
            raise EgressPolicyViolationError(f"Link-local/metadata IP {ip} is unconditionally forbidden")
        if egress_policy == "private_network_only" and not _is_private_or_loopback(ip):
            raise EgressPolicyViolationError(
                f"Host '{host}' resolved to non-private IP {ip}; blocked by private_network_only policy"
            )

    return ValidatedEndpoint(
        provider=prov,
        scheme=parsed.scheme,
        hostname=host,
        port=port,
        pinned_ip=str(resolved_ips[0]),
        base_url=effective_url,
    )


class _PinnedIPAsyncTransport(httpx.AsyncHTTPTransport):
    """HTTPX transport enforcing exact validated endpoint (scheme, host, port, pinned IP, TLS SNI)."""

    def __init__(self, endpoint: ValidatedEndpoint, **kwargs) -> None:
        super().__init__(**kwargs)
        self._endpoint = endpoint

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        req_host = (request.url.host or "").lower()
        req_port = request.url.port or (443 if request.url.scheme == "https" else 80)
        if (
            request.url.scheme != self._endpoint.scheme
            or req_host != self._endpoint.hostname
            or req_port != self._endpoint.port
        ):
            raise EgressPolicyViolationError(
                f"Outbound request target {request.url.scheme}://{req_host}:{req_port} "
                f"does not match validated endpoint {self._endpoint.scheme}://{self._endpoint.hostname}:{self._endpoint.port}"
            )
        # Pin connection destination to the exact validated IP while preserving Host header and TLS SNI
        pinned_host = f"[{self._endpoint.pinned_ip}]" if ":" in self._endpoint.pinned_ip else self._endpoint.pinned_ip
        pinned_url = request.url.copy_with(host=pinned_host, port=self._endpoint.port)
        headers = request.headers.copy()
        host_header = (
            f"{self._endpoint.hostname}:{self._endpoint.port}"
            if self._endpoint.port not in (80, 443)
            else self._endpoint.hostname
        )
        headers["host"] = host_header
        extensions = dict(request.extensions or {})
        if self._endpoint.scheme == "https":
            extensions["sni_hostname"] = self._endpoint.hostname.encode("ascii")
        pinned_req = httpx.Request(
            method=request.method,
            url=pinned_url,
            headers=headers,
            stream=request.stream,
            extensions=extensions,
        )
        return await super().handle_async_request(pinned_req)


def build_pinned_httpx_client(endpoint: ValidatedEndpoint, *, timeout: float = 45.0) -> httpx.AsyncClient:
    """Create a hardened AsyncClient: no ambient proxies, no redirects, pinned validated IP + TLS SNI."""
    return httpx.AsyncClient(
        transport=_PinnedIPAsyncTransport(endpoint),
        trust_env=False,
        follow_redirects=False,
        timeout=timeout,
    )
