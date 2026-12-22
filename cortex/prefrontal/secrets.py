"""Strict `.env`-only secret management and inline-secret guard for `brain.toml`.

All API keys, tokens, and credentials MUST live exclusively in `.env` (or process
environment variables). `brain.toml` may only store environment variable *names*
(e.g. `api_key_env = "ANTHROPIC_API_KEY"`), never raw secret values.
"""

from __future__ import annotations

import contextlib
import os
import re
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

_ENV_LOADED = False

# Key names that must never appear directly in brain.toml (use `*_env` instead).
_FORBIDDEN_SECRET_KEYS = frozenset({
    "api_key",
    "apikey",
    "secret",
    "secret_key",
    "token",
    "auth_token",
    "access_token",
    "bot_token",
    "waker_token",
    "password",
    "passwd",
    "private_key",
})

# Value patterns that strongly indicate a leaked raw API key / credential (standalone or embedded).
_SECRET_VALUE_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{16,}"),          # OpenAI / DeepSeek / Moonshot
    re.compile(r"(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_\-]{16,}"),      # Anthropic
    re.compile(r"(?<![A-Za-z0-9])sk-or-v1-[A-Za-z0-9]{16,}"),       # OpenRouter
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_\-]{20,}"),         # Google / Gemini
    re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}"),      # GitHub tokens
    re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}"),                # AWS access keys
    re.compile(r"(?<![A-Za-z0-9])\d{7,12}:[A-Za-z0-9_\-]{25,}"),    # Telegram Bot tokens
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{12,}"),             # Bearer auth headers
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
)


def redact_secrets_in_text(text: str) -> str:
    """Scrub raw API keys, Telegram bot tokens, Bearer tokens, and PEM keys from error/log strings."""
    cleaned = str(text or "").replace("\x00", "")
    for pat in _SECRET_VALUE_PATTERNS:
        cleaned = pat.sub("<REDACTED>", cleaned)
    return cleaned


def load_env_once(env_path: str | Path | None = None) -> None:
    """Load `.env` into process environment once (safe to call repeatedly)."""
    global _ENV_LOADED
    if _ENV_LOADED and env_path is None:
        return
    if load_dotenv is not None:
        if env_path is not None:
            load_dotenv(dotenv_path=Path(env_path), override=False)
        else:
            load_dotenv(override=False)
    _ENV_LOADED = True


def resolve_secret(env_var: str | None) -> str | None:
    """Resolve a secret strictly from environment / `.env` by variable name."""
    if not env_var or not isinstance(env_var, str):
        return None
    load_env_once()
    val = os.getenv(env_var.strip())
    return val if val else None


def is_secret_configured(env_var: str | None) -> bool:
    """Return True if the named secret exists and is non-empty (without exposing it)."""
    return resolve_secret(env_var) is not None


def assert_no_inline_secrets(data: Any, path: str = "") -> None:
    """Recursively validate that a config dict contains zero raw secrets.

    Raises ValueError if a forbidden raw-secret key or known secret-formatted string
    is found anywhere inside `data`.
    """
    if isinstance(data, dict):
        for key, value in data.items():
            key_str = str(key)
            key_lower = key_str.lower()
            loc = f"{path}.{key_str}" if path else key_str

            # Allow `*_env` keys that reference an environment variable name
            if key_lower in _FORBIDDEN_SECRET_KEYS:
                raise ValueError(
                    f"Raw secret key '{loc}' is forbidden in brain.toml. "
                    f"Store the secret in .env and reference it via '{key_str}_env'."
                )
            assert_no_inline_secrets(value, loc)

    elif isinstance(data, list):
        for idx, item in enumerate(data):
            assert_no_inline_secrets(item, f"{path}[{idx}]")

    elif isinstance(data, str):
        stripped = data.strip()
        for pattern in _SECRET_VALUE_PATTERNS:
            if pattern.search(stripped):
                raise ValueError(
                    f"Value at '{path}' looks like a raw API key/token. "
                    "Move it to .env and store only the environment variable name in brain.toml."
                )


_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,64}$")
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _default_env_path() -> Path:
    return Path(os.getenv("BRAIN_ENV_PATH", str(_REPO_ROOT / ".env"))).resolve()


def _format_env_value(value: str) -> str:
    """Safely serialize a single-line secret value for `.env`."""
    if any(ch in value for ch in (" ", "\t", "#", '"', "'")):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def set_env_secret(
    env_name: str,
    value: str,
    *,
    allowed_names: set[str] | frozenset[str],
    env_path: str | Path | None = None,
) -> dict[str, Any]:
    """Write-only helper to persist an allowlisted API key strictly to Desktop's `.env` (chmod 600)."""
    name = (env_name or "").strip()
    if not _ENV_NAME_RE.match(name) or name not in allowed_names:
        raise ValueError(f"Environment variable '{name}' is not in the permitted provider secret allowlist.")
    if not isinstance(value, str):
        raise TypeError("Secret value must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Secret value cannot be empty. Use DELETE to clear a secret.")
    if len(cleaned) > 512 or any(bad in cleaned for bad in ("\n", "\r", "\x00")):
        raise ValueError("Invalid secret format (must be a single line <= 512 chars).")

    target = Path(env_path).resolve() if env_path is not None else _default_env_path()
    lines = target.read_text(encoding="utf-8").splitlines() if target.is_file() else []
    new_line = f"{name}={_format_env_value(cleaned)}"
    key_prefix = f"{name}="

    updated = False
    out_lines: list[str] = []
    for ln in lines:
        stripped = ln.lstrip()
        if stripped.startswith((key_prefix, f"export {key_prefix}")):
            if not updated:
                out_lines.append(new_line)
                updated = True
            continue
        out_lines.append(ln)
    if not updated:
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append(new_line)

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".env.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(out_lines) + "\n")
    except Exception:
        with contextlib.suppress(OSError):
            os.close(fd)
        raise
    os.chmod(tmp, 0o600)
    tmp.replace(target)
    os.chmod(target, 0o600)

    os.environ[name] = cleaned
    return {"ok": True, "env_name": name, "secret_configured": True}


def clear_env_secret(
    env_name: str,
    *,
    allowed_names: set[str] | frozenset[str],
    env_path: str | Path | None = None,
) -> dict[str, Any]:
    """Remove an allowlisted secret from Desktop's `.env` and process environment."""
    name = (env_name or "").strip()
    if not _ENV_NAME_RE.match(name) or name not in allowed_names:
        raise ValueError(f"Environment variable '{name}' is not in the permitted provider secret allowlist.")

    target = Path(env_path).resolve() if env_path is not None else _default_env_path()
    if target.is_file():
        lines = target.read_text(encoding="utf-8").splitlines()
        key_prefix = f"{name}="
        out_lines = [
            ln for ln in lines
            if not (ln.lstrip().startswith(key_prefix) or ln.lstrip().startswith(f"export {key_prefix}"))
        ]
        tmp = target.with_suffix(".env.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(("\n".join(out_lines) + "\n") if out_lines else "")
        except Exception:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        os.chmod(tmp, 0o600)
        tmp.replace(target)
        os.chmod(target, 0o600)

    os.environ.pop(name, None)
    return {"ok": True, "env_name": name, "secret_configured": False}
