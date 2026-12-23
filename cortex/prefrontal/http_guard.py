"""L0 HTTP Security Guard: blocks Drive-By Browser CSRF and DNS Rebinding on local/LAN servers.

Zero upward imports. Mounted on both `cortex.app` (Desktop Orchestrator) and `router.py` (Pi Hub)
to defeat:
  1. Drive-by browser CSRF: any public webpage (`Origin: https://evil.example` or
     `Sec-Fetch-Site: cross-site`) attempting `POST`/`PUT`/`PATCH`/`DELETE` or sensitive GETs
     (`/wake-desktop`) against `127.0.0.1:8000` or `<pi-ip>:8001`.
  2. DNS Rebinding: public attacker domains (`Host: attacker.example:8000`) rebounding to
     `127.0.0.1` or private LAN IPs to impersonate same-origin requests.
"""

from __future__ import annotations

import ipaddress
import os
import re
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SENSITIVE_GET_PATHS = frozenset({"/wake-desktop"})
_DEFAULT_TEST_AND_LOCAL_HOSTS = frozenset({
    "localhost",
    "localhost.localdomain",
    "127.0.0.1",
    "::1",
    "testserver",
    "human.test",
    "router.test",
    "human.local",
})

# Strict CORS regex allowing ONLY loopback, RFC1918 LAN, Tailscale CGNAT (100.64.0.0/10), and .local mDNS
LOCAL_LAN_CORS_ORIGIN_REGEX = (
    r"^https?://("
    r"localhost|127\.0\.0\.1|\[::1\]|"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
    r"100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}|"
    r"[a-zA-Z0-9-]+\.local"
    r")(:\d{1,5})?$"
)
_ORIGIN_REGEX_COMPILED = re.compile(LOCAL_LAN_CORS_ORIGIN_REGEX, re.IGNORECASE)


def _extra_allowed_hosts() -> set[str]:
    raw = os.getenv("BRAIN_ALLOWED_HOSTS", "") + "," + os.getenv("HUMAN_ALLOWED_HOSTS", "")
    return {h.strip().lower().rstrip(".") for h in raw.split(",") if h.strip()}


def extract_hostname(host_or_url: str) -> str:
    """Extract normalized lowercase hostname from either a `Host` header (`a:8000`, `[::1]:8000`) or full URL."""
    raw = (host_or_url or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        try:
            return (urlparse(raw).hostname or "").strip().lower().rstrip(".")
        except ValueError:
            return ""
    try:
        return (urlparse(f"http://{raw}").hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return ""


def is_allowed_local_host(hostname: str) -> bool:
    """Return True iff `hostname` is loopback, private RFC1918/Tailscale LAN, `.local`, test host, or allowlisted."""
    h = (hostname or "").strip().lower().rstrip(".")
    if not h:
        return False
    if h in _DEFAULT_TEST_AND_LOCAL_HOSTS or h in _extra_allowed_hosts():
        return True
    if h.endswith(".local") and ".." not in h and "/" not in h:
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # Block cloud metadata / unspecified / multicast explicitly
    if str(ip) == "169.254.169.254" or ip.is_unspecified or ip.is_multicast:
        return False
    if ip.is_loopback or ip.is_private:
        return True
    # Tailscale CGNAT range 100.64.0.0/10
    return isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.IPv4Network("100.64.0.0/10")


def _is_loopback_host(hostname: str) -> bool:
    h = (hostname or "").strip().lower().rstrip(".")
    if h in _DEFAULT_TEST_AND_LOCAL_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(h)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        return ip.is_loopback
    except ValueError:
        return False


def _is_allowed_origin(origin_host: str, target_host: str) -> bool:
    """Allow same-host, loopback-to-loopback, explicitly allowlisted, or same-LAN non-loopback origins."""
    if not origin_host:
        return False
    if origin_host == target_host or origin_host in _extra_allowed_hosts():
        return True
    if _is_loopback_host(target_host):
        return _is_loopback_host(origin_host)
    return is_allowed_local_host(origin_host)


def install_http_security_guard(app: FastAPI) -> None:
    """Attach DNS Rebinding & Drive-By CSRF middleware to a local/LAN FastAPI app."""

    @app.middleware("http")
    async def _dns_rebinding_and_csrf_guard(request: Request, call_next):
        host_hdr = request.headers.get("host", "")
        host_name = extract_hostname(host_hdr)
        if host_hdr and not is_allowed_local_host(host_name):
            return JSONResponse(
                status_code=403,
                content={"error": f"Rejected untrusted Host header '{host_name}' (DNS rebinding guard)."},
            )

        is_sensitive = request.method in _MUTATING_METHODS or request.url.path in _SENSITIVE_GET_PATHS
        if is_sensitive:
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(
                    status_code=403,
                    content={"error": "Rejected cross-site browser request (Sec-Fetch-Site: cross-site CSRF guard)."},
                )
            origin_hdr = request.headers.get("origin", "").strip()
            if origin_hdr:
                if origin_hdr.lower() == "null":
                    return JSONResponse(
                        status_code=403,
                        content={"error": "Rejected opaque 'Origin: null' browser request (CSRF guard)."},
                    )
                origin_host = extract_hostname(origin_hdr)
                if not _is_allowed_origin(origin_host, host_name):
                    return JSONResponse(
                        status_code=403,
                        content={"error": f"Rejected cross-origin request from '{origin_host}' (CSRF guard)."},
                    )

        return await call_next(request)
