"""Strict `.env`-only secret management and inline-secret guard for `brain.toml`.

All API keys, tokens, and credentials MUST live exclusively in `.env` (or process
environment variables). `brain.toml` may only store environment variable *names*
(e.g. `api_key_env = "ANTHROPIC_API_KEY"`), never raw secret values.
"""

from __future__ import annotations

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

# Value patterns that strongly indicate a leaked raw API key / credential.
_SECRET_VALUE_PATTERNS = (
    re.compile(r"^sk-[A-Za-z0-9_\-]{16,}$"),          # OpenAI / DeepSeek / Moonshot
    re.compile(r"^sk-ant-[A-Za-z0-9_\-]{16,}$"),      # Anthropic
    re.compile(r"^sk-or-v1-[A-Za-z0-9]{16,}$"),       # OpenRouter
    re.compile(r"^AIza[0-9A-Za-z_\-]{20,}$"),         # Google / Gemini
    re.compile(r"^gh[pousr]_[A-Za-z0-9]{20,}$"),      # GitHub tokens
    re.compile(r"^\d{7,12}:[A-Za-z0-9_\-]{25,}$"),    # Telegram Bot tokens
)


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
            if pattern.match(stripped):
                raise ValueError(
                    f"Value at '{path}' looks like a raw API key/token. "
                    "Move it to .env and store only the environment variable name in brain.toml."
                )
