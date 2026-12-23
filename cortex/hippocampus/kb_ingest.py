"""Knowledge Base ingestion pipeline: local files, directories, and SSRF-safe web pages."""

from __future__ import annotations

import html
import ipaddress
import os
import re
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from cortex.hippocampus.kb_store import KBEntry, KBKind, KBStore, kb_store
from cortex.prefrontal.secrets import redact_secrets_in_text
from cortex.prefrontal.state import state

_ALLOWED_TEXT_EXTS = frozenset({
    ".md", ".txt", ".rst", ".py", ".ts", ".tsx", ".js", ".jsx",
    ".json", ".toml", ".yaml", ".yml", ".sh", ".sql", ".html",
})
_SKIP_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
    ".ruff_cache", "dist", "build", ".cline_logs", ".cline_context",
    ".ssh", ".gnupg", ".aws", ".kube",
})
_BLOCKED_SYSTEM_PREFIXES = ("/etc", "/proc", "/sys", "/dev", "/root/.ssh")
_SENSITIVE_NAME_PATTERNS = (
    re.compile(r"^\.env(\..+)?$", re.IGNORECASE),
    re.compile(r"^\.(netrc|git-credentials|npmrc|pypirc)$", re.IGNORECASE),
    re.compile(r"^(id_rsa|id_ed25519|id_ecdsa)(\..+)?$", re.IGNORECASE),
    re.compile(r"(secret|credential|password|private[_-]?key|brain_spend)", re.IGNORECASE),
)
_SENSITIVE_EXTS = frozenset({".pem", ".key", ".p12", ".pfx", ".kdbx"})


def assert_safe_ingest_path(path: Path) -> None:
    """Reject sensitive system directories, null bytes, and credential/secret filenames from KB ingestion."""
    if "\x00" in str(path):
        raise PermissionError("Refused to ingest path containing null byte.")
    resolved = path.expanduser().resolve()
    as_posix = resolved.as_posix()
    for prefix in _BLOCKED_SYSTEM_PREFIXES:
        if as_posix == prefix or as_posix.startswith(prefix + "/"):
            raise PermissionError(f"Refused to ingest restricted system path: {resolved}")
    for part in resolved.parts:
        if part in (".ssh", ".gnupg", ".aws", ".kube"):
            raise PermissionError(f"Refused to ingest sensitive directory '{part}': {resolved}")
    if ".config" in resolved.parts and "human" in resolved.parts:
        raise PermissionError(f"Refused to ingest hu.ma.n credential directory: {resolved}")
    if resolved.suffix.lower() in _SENSITIVE_EXTS:
        raise PermissionError(f"Refused to ingest private key/certificate file: {resolved.name}")
    for pat in _SENSITIVE_NAME_PATTERNS:
        if pat.search(resolved.name):
            raise PermissionError(f"Refused to ingest sensitive file: {resolved.name}")


def _validate_public_url(url: str) -> str:
    """Validate HTTP(S) URL and block SSRF against loopback, private, link-local, metadata IPs, and creds."""
    raw = (url or "").strip()
    if not raw or any(ch in raw for ch in ("\x00", "\r", "\n")):
        raise ValueError("Invalid URL containing control characters.")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'. Only http/https allowed.")
    if parsed.username or parsed.password:
        raise ValueError("Embedded URL credentials are forbidden.")
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("URL is missing a hostname.")

    lower_host = hostname.lower()
    if lower_host in ("localhost", "localhost.localdomain") or lower_host.endswith(".local"):
        raise ValueError(f"Blocked internal/local hostname: {hostname}")

    try:
        infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError as e:
        raise ValueError(f"DNS resolution failed for {hostname}: {e}") from e

    for info in infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        # `not ip_obj.is_global` catches Tailscale CGNAT (100.64.0.0/10) where `is_private` is False!
        if (
            not ip_obj.is_global
            or ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError(f"Blocked SSRF target IP {ip_str} for host {hostname}")

    return url.strip()


def _strip_html(raw_html: str) -> tuple[str, str]:
    """Extract page title and clean plain text from HTML."""
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.IGNORECASE | re.DOTALL)
    title = html.unescape(title_match.group(1)).strip() if title_match else ""
    cleaned = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", raw_html, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<[^>]+>", "\n", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    return title, "\n".join(lines)


def ingest_local_file(
    file_path: str | Path,
    *,
    namespace: str = "core",
    kind: KBKind = "doc",
    tags: list[str] | None = None,
    title: str | None = None,
    store: KBStore | None = None,
    max_chars: int = 80000,
) -> KBEntry:
    """Ingest a local text/markdown/code file into the Knowledge Base."""
    target_store = store or kb_store
    p = Path(os.path.expanduser(str(file_path))).resolve()
    assert_safe_ingest_path(p)
    if not p.is_file():
        raise FileNotFoundError(f"File not found: {p}")

    raw = redact_secrets_in_text(p.read_text(encoding="utf-8", errors="replace")[:max_chars])
    doc_title = title or p.stem.replace("_", " ").replace("-", " ").strip()
    if p.suffix.lower() in (".html", ".htm"):
        extracted_title, raw = _strip_html(raw)
        if extracted_title and not title:
            doc_title = extracted_title

    return target_store.put(
        title=doc_title or p.name,
        content=raw,
        kind=kind,
        namespace=namespace,
        tags=list(tags or []) + [p.suffix.lstrip(".") or "file"],
        source=f"file:{p}",
        metadata={"filename": p.name, "ext": p.suffix.lower()},
    )


def ingest_local_directory(
    dir_path: str | Path,
    *,
    namespace: str = "core",
    kind: KBKind = "doc",
    tags: list[str] | None = None,
    store: KBStore | None = None,
    max_files: int = 50,
) -> list[KBEntry]:
    """Recursively ingest supported text/code files from a directory into the KB."""
    root = Path(os.path.expanduser(str(dir_path))).resolve()
    assert_safe_ingest_path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"Directory not found: {root}")

    ingested: list[KBEntry] = []
    for cur_root, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
        for fname in sorted(files):
            if len(ingested) >= max_files:
                return ingested
            fpath = Path(cur_root) / fname
            if fpath.suffix.lower() not in _ALLOWED_TEXT_EXTS:
                continue
            try:
                resolved_file = fpath.resolve()
                if os.path.commonpath([str(root), str(resolved_file)]) != str(root):
                    continue  # Skip symlinks escaping the ingested directory root
                assert_safe_ingest_path(resolved_file)
            except (PermissionError, ValueError, OSError):
                continue
            rel = str(fpath.relative_to(root))
            entry = ingest_local_file(
                fpath,
                namespace=namespace,
                kind=kind,
                tags=tags,
                title=rel,
                store=store,
            )
            ingested.append(entry)
    return ingested


async def ingest_web_url(
    url: str,
    *,
    namespace: str = "web",
    kind: KBKind = "doc",
    tags: list[str] | None = None,
    title: str | None = None,
    store: KBStore | None = None,
    max_chars: int = 50000,
) -> KBEntry:
    """Fetch a public web page with SSRF validation on every redirect hop and ingest into KB."""
    target_store = store or kb_store
    current_url = _validate_public_url(url)

    client = state.http_client
    owns_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=8.0))
        owns_client = True

    try:
        byte_cap = min(1_048_576, max(16384, int(max_chars) * 4))
        status_code = 0
        content_type = ""
        raw_bytes = b""
        for _ in range(5):
            async with client.stream("GET", current_url, follow_redirects=False, timeout=20.0) as resp:
                status_code = resp.status_code
                content_type = resp.headers.get("content-type", "").lower()
                if status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        break
                    current_url = _validate_public_url(urljoin(current_url, loc))
                    continue
                if status_code == 200:
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes():
                        rem = byte_cap - total
                        if rem <= 0:
                            break
                        piece = chunk[:rem]
                        chunks.append(piece)
                        total += len(piece)
                    raw_bytes = b"".join(chunks)
                break

        if status_code != 200:
            raise RuntimeError(f"Failed to fetch {current_url} (HTTP {status_code})")

        body = raw_bytes.decode("utf-8", errors="replace")[: max_chars * 2]
        if "html" in content_type or "<html" in body[:500].lower():
            page_title, clean_text = _strip_html(body)
        else:
            page_title, clean_text = "", body

        final_title = title or page_title or urlparse(current_url).netloc + urlparse(current_url).path
        return target_store.put(
            title=final_title[:120],
            content=redact_secrets_in_text(clean_text[:max_chars]),
            kind=kind,
            namespace=namespace,
            tags=list(tags or []) + ["web"],
            source=current_url,
            metadata={"url": current_url, "content_type": content_type},
        )
    finally:
        if owns_client:
            await client.aclose()


def ingest_raw_text(
    *,
    title: str,
    content: str,
    namespace: str = "core",
    kind: KBKind = "doc",
    tags: list[str] | None = None,
    source: str = "user_content",
    metadata: dict[str, Any] | None = None,
    store: KBStore | None = None,
) -> KBEntry:
    """Directly add user-provided text, skill, tool, or subagent definition into the KB."""
    target_store = store or kb_store
    return target_store.put(
        title=title,
        content=redact_secrets_in_text(content),
        kind=kind,
        namespace=namespace,
        tags=tags,
        source=source,
        metadata=metadata,
    )
