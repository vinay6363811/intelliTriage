"""URL safety and SSRF-prevention helpers for alert annotations and outbound webhooks."""

import ipaddress
import socket
from urllib.parse import urlparse


def sanitize_http_url(value: str | None) -> str | None:
    """Allow only http:// or https:// URLs; return None for unsafe schemes."""
    if not value:
        return None
    candidate = value.strip()
    parsed = urlparse(candidate)
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return candidate
    return None


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if IP belongs to loopback, private, link-local, multicast, or reserved space."""
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


_OFFLINE_PUSH_ALLOWLIST: tuple[str, ...] = (
    "fcm.googleapis.com",
    "android.googleapis.com",
    "updates.push.services.mozilla.com",
    "web.push.apple.com",
    "push.apple.com",
    "notify.windows.com",
)


def _host_matches_allowlist(hostname: str, allowed_hosts: list[str] | tuple[str, ...]) -> bool:
    if "*" in allowed_hosts:
        return True
    for entry in allowed_hosts:
        clean = entry.strip().lower().lstrip(".")
        if not clean:
            continue
        if hostname == clean or hostname.endswith(f".{clean}"):
            return True
    return False


def _parse_public_https_url(value: str | None) -> tuple[str, str] | None:
    """Validate basic HTTPS URL syntax and reject loopback/private/link-local literal hosts."""
    if not value:
        return None
    candidate = value.strip()
    if not candidate or len(candidate) > 1024:
        return None

    parsed = urlparse(candidate)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    try:
        if parsed.port not in (None, 443):
            return None
    except ValueError:
        return None

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return None
    if (
        hostname in {"localhost", "localhost.localdomain"}
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
        or hostname.endswith(".localhost")
    ):
        return None

    # Reject literal IPs that fall inside non-global / internal ranges
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_forbidden_ip(ip_literal):
            return None
    elif "." not in hostname:
        return None

    return candidate, hostname


def _check_resolved_ips(
    hostname: str,
    candidate: str,
    *,
    allow_on_dns_error: bool,
) -> str | None:
    """Resolve DNS when reachable and block any non-global target IP."""
    try:
        addr_infos = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return candidate if allow_on_dns_error else None

    for _family, _socktype, _proto, _canonname, sockaddr in addr_infos:
        ip_str = str(sockaddr[0]).split("%")[0]
        resolved_ip = ipaddress.ip_address(ip_str)
        if _is_forbidden_ip(resolved_ip):
            return None

    return candidate


def validate_outbound_webhook_url(
    value: str | None,
    *,
    allowed_hosts: list[str] | None = None,
) -> str | None:
    """Validate outbound webhook URL strictly against HTTPS, host allowlist, and SSRF IP rules."""
    parsed = _parse_public_https_url(value)
    if parsed is None:
        return None
    candidate, hostname = parsed

    if allowed_hosts is not None and not _host_matches_allowlist(hostname, allowed_hosts):
        return None

    # Fail closed when arbitrary hosts are enabled without DNS; allow strict allowlisted hosts
    allow_offline = bool(allowed_hosts) and "*" not in (allowed_hosts or [])
    return _check_resolved_ips(hostname, candidate, allow_on_dns_error=allow_offline)


def validate_push_endpoint(value: str | None) -> str | None:
    """Validate Web Push subscription endpoints against HTTPS and SSRF rules."""
    parsed = _parse_public_https_url(value)
    if parsed is None:
        return None
    candidate, hostname = parsed
    allow_offline = _host_matches_allowlist(hostname, _OFFLINE_PUSH_ALLOWLIST)
    return _check_resolved_ips(hostname, candidate, allow_on_dns_error=allow_offline)


def mask_webhook_url(value: str | None) -> str | None:
    """Return a non-secret summary of a webhook destination (scheme + host prefix)."""
    if not value:
        return None
    parsed = urlparse(value.strip())
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}/****"
