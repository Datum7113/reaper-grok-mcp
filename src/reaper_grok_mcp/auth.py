"""Bearer-token checks for the Streamable HTTP endpoint."""

from __future__ import annotations

import hashlib
import hmac

from mcp.server.transport_security import TransportSecuritySettings


def authorization_matches(header_value: str | None, token: str) -> bool:
    """Return True when ``header_value`` is ``Bearer <token>``.

    The comparison hashes both sides first so a different length cannot skip
    ``hmac.compare_digest`` and so the check does not leak the secret through
    an early return on the token bytes.
    """
    presented = ""
    scheme_ok = False
    if header_value:
        scheme, separator, rest = header_value.partition(" ")
        if separator and scheme.lower() == "bearer":
            scheme_ok = True
            presented = rest.strip()
    if not token or not presented:
        scheme_ok = False
        presented = presented if presented else ""
    given = hashlib.sha256(presented.encode("utf-8")).digest()
    expected = hashlib.sha256(token.encode("utf-8")).digest()
    return hmac.compare_digest(given, expected) and scheme_ok


def is_loopback(host: str) -> bool:
    return host.strip().lower() in {"127.0.0.1", "localhost", "::1"}


def security_settings(*, disable_host_check: bool, allowed_hosts: list[str]) -> TransportSecuritySettings:
    """Host/Origin allowlist for DNS-rebinding protection.

    Tunnel hostnames (``*.ts.net``, ``*.trycloudflare.com``, and any hostname
    Cloudflare assigns) are not known in advance. ``--tunnel`` turns the host
    check off. The process still binds to loopback by default and still
    requires the bearer token.
    """
    if disable_host_check:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", "127.0.0.1", "localhost", "[::1]"]
    origins = [
        "http://127.0.0.1:*",
        "http://localhost:*",
        "http://[::1]:*",
        "http://127.0.0.1",
        "http://localhost",
    ]
    for extra in allowed_hosts:
        item = extra.strip()
        if not item:
            continue
        hosts.append(item)
        if not item.endswith(":*"):
            hosts.append(f"{item}:*")
        bare = item[:-2] if item.endswith(":*") else item
        for scheme in ("http", "https"):
            origins.append(f"{scheme}://{bare}")
            origins.append(f"{scheme}://{bare}:*")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )
