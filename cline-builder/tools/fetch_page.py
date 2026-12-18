#!/usr/bin/env python3
"""
Safe Web Documentation / Page Fetcher for Cline Builder
Fetches a webpage, strips scripts and styles, and prints sanitized readable text.
Limits character count to 6000 characters to protect LLM context windows.
"""
import ipaddress
import re
import socket
import sys
import urllib.parse

import httpx

MAX_CHARS = 6000
MAX_REDIRECTS = 5

_BLOCKED_HOSTS = frozenset({
    "localhost",
    "host.docker.internal",
    "gateway.docker.internal",
    "metadata.google.internal",
    "metadata",
})
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


def _is_public_ip(ip_str: str) -> bool:
    """Return True only for globally routable public IPv4/IPv6 addresses."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def validate_public_url(url: str) -> tuple[bool, str]:
    """Validate that a URL uses http(s) and resolves exclusively to public IP addresses."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, f"Blocked URL scheme '{parsed.scheme or 'none'}' (only http/https allowed)."
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return False, "Missing hostname in URL."
    if hostname in _BLOCKED_HOSTS or hostname.endswith(_BLOCKED_SUFFIXES):
        return False, f"Blocked internal host '{hostname}'."

    # Check literal IP first without DNS
    try:
        ipaddress.ip_address(hostname)
        if not _is_public_ip(hostname):
            return False, f"Blocked non-public IP address '{hostname}'."
        return True, ""
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        return False, f"Could not resolve host '{hostname}': {e}"

    addrs = {info[4][0] for info in infos if info and info[4]}
    if not addrs:
        return False, f"No addresses resolved for host '{hostname}'."
    for addr in addrs:
        if not _is_public_ip(addr):
            return False, f"Blocked host '{hostname}' resolving to non-public address '{addr}'."
    return True, ""


def fetch_and_clean(url: str, max_chars: int = MAX_CHARS, timeout: float = 15.0) -> tuple[bool, str]:
    """
    Safely fetch a public HTTP(S) page with per-hop SSRF validation on redirects,
    then return (ok, cleaned_text_or_error).
    """
    current_url = url.strip()
    if not current_url.startswith(("http://", "https://")):
        current_url = "https://" + current_url

    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
    }

    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            allowed, reason = validate_public_url(current_url)
            if not allowed:
                return False, f"Blocked URL `{current_url}`: {reason}"

            resp = client.get(current_url, headers=headers)
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                if not location:
                    return False, f"Redirect without Location header from `{current_url}`"
                current_url = urllib.parse.urljoin(current_url, location)
                continue

            if resp.status_code != 200:
                return False, f"Failed to fetch page (HTTP {resp.status_code})"

            text = sanitize_html(resp.text)
            if not text:
                return True, ""
            if len(text) > max_chars:
                text = text[:max_chars] + f"\n\n... [Truncated at {max_chars} characters]"
            return True, text

    return False, f"Too many redirects fetching `{url}`"

def sanitize_html(html: str) -> str:
    # Remove script and style tags
    cleaned = re.sub(r'<script.*?</script>', '', html, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'<style.*?</style>', '', cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'<noscript.*?</noscript>', '', cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'<header.*?</header>', '', cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'<footer.*?</footer>', '', cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'<nav.*?</nav>', '', cleaned, flags=re.DOTALL | re.IGNORECASE)

    # Convert headings and paragraphs
    cleaned = re.sub(r'<h[1-6][^>]*>(.*?)</h[1-6]>', r'\n\n### \1\n', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'<p[^>]*>(.*?)</p>', r'\n\1\n', cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'<li[^>]*>(.*?)</li>', r'\n- \1', cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'<code[^>]*>(.*?)</code>', r'`\1`', cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'<pre[^>]*>(.*?)</pre>', r'\n```\n\1\n```\n', cleaned, flags=re.DOTALL | re.IGNORECASE)

    # Strip remaining HTML tags
    cleaned = re.sub(r'<[^>]+>', ' ', cleaned)

    # Normalize whitespace and HTML entities
    cleaned = cleaned.replace('&quot;', '"').replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&nbsp;', ' ')
    cleaned = re.sub(r'[ \t]+', ' ', cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned.strip()

def main():
    if len(sys.argv) < 2:
        print("Usage: fetch-page <url>")
        sys.exit(1)

    url = sys.argv[1].strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    try:
        ok, text = fetch_and_clean(url, max_chars=MAX_CHARS)
        if not ok:
            print(text)
            sys.exit(1)
        if not text:
            print("Page returned empty content.")
            return
        print(f"### Documentation from `{url}`:\n")
        print(text)
    except Exception as e:  # noqa: BLE001
        print(f"Error fetching page: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
