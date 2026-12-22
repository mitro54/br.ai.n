"""Multimodal media download, STT/TTS dispatch, and safe document extraction for Telegram."""

from __future__ import annotations

import base64
import logging
import os
import re
import zlib
from pathlib import Path
from typing import Any

import httpx

from cortex.prefrontal.secrets import redact_secrets_in_text

logger = logging.getLogger("Bob-Telegram")

MAX_VOICE_BYTES = 10 * 1024 * 1024   # 10 MiB
MAX_PHOTO_BYTES = 10 * 1024 * 1024   # 10 MiB
MAX_DOCUMENT_BYTES = 5 * 1024 * 1024 # 5 MiB
MAX_PDF_STREAM_BYTES = 2 * 1024 * 1024  # 2 MiB decompression ceiling per PDF stream (anti-zlib-bomb)
MAX_PDF_STREAMS = 24
MAX_DOC_TEXT_CHARS = 24_000

ALLOWED_DOC_EXTS = frozenset({
    ".txt", ".md", ".markdown", ".py", ".json", ".yaml", ".yml", ".toml",
    ".csv", ".tsv", ".log", ".html", ".htm", ".xml", ".js", ".ts", ".tsx",
    ".jsx", ".css", ".sh", ".rs", ".go", ".c", ".cpp", ".h", ".java", ".sql",
    ".pdf",
})

_VISION_MODEL_HINTS = (
    "vision", "gpt-4o", "gpt-4.1", "gpt-5", "claude-3", "claude-4",
    "claude-sonnet", "claude-opus", "claude-haiku", "gemini", "gemma-4", "gemma4",
    "pixtral", "llava", "qwen2-vl", "qwen2.5-vl", "qwen3-vl", "qwen3.5", "qwen4", "-vl",
)


def is_safe_telegram_file_path(file_path: str) -> bool:
    raw = (file_path or "").strip()
    if not raw or raw.startswith("/") or "\\" in raw or "\x00" in raw or "\r" in raw or "\n" in raw:
        return False
    parts = raw.split("/")
    return not any(p in ("", ".", "..") for p in parts)


async def download_telegram_file(
    client: httpx.AsyncClient,
    token: str,
    file_id: str,
    *,
    max_bytes: int = MAX_PHOTO_BYTES,
) -> tuple[bytes | None, str]:
    """Safely download a Telegram attachment by `file_id` with strict path and byte ceilings."""
    if not token or not file_id:
        return None, "Missing Telegram token or file_id."
    try:
        r_meta = await client.get(
            f"https://api.telegram.org/bot{token}/getFile",
            params={"file_id": file_id},
            timeout=15.0,
        )
        if r_meta.status_code != 200:
            return None, f"Telegram getFile returned HTTP {r_meta.status_code}."
        info = (r_meta.json() or {}).get("result") or {}
        file_size = int(info.get("file_size") or 0)
        if file_size > max_bytes:
            return None, f"Attachment exceeds limit ({file_size} > {max_bytes} bytes)."
        file_path = str(info.get("file_path") or "").strip()
        if not is_safe_telegram_file_path(file_path):
            return None, "Rejected unsafe Telegram file_path."

        r_dl = await client.get(
            f"https://api.telegram.org/file/bot{token}/{file_path}",
            timeout=30.0,
        )
        if r_dl.status_code != 200:
            return None, f"Telegram file download returned HTTP {r_dl.status_code}."
        data = r_dl.content
        if len(data) > max_bytes:
            return None, f"Downloaded attachment exceeds limit ({len(data)} > {max_bytes} bytes)."
        return data, ""
    except (httpx.HTTPError, ValueError, OSError) as exc:
        return None, redact_secrets_in_text(f"Telegram file download failed: {exc}")


def _extract_pdf_text_fallback(data: bytes) -> str:
    """Best-effort PDF text extractor (uses pypdf if installed, else lightweight stream parser)."""
    try:
        import io

        from pypdf import PdfReader  # type: ignore[import-not-found]

        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages[:40]]
        joined = "\n\n".join(p.strip() for p in pages if p.strip())
        if joined:
            return joined
    except Exception as exc:  # noqa: BLE001
        logger.debug("pypdf extraction unavailable/failed, using stream fallback: %s", exc)

    # Pure-Python fallback: bounded FlateDecode decompression (immune to zlib/PDF decompression bombs!)
    chunks: list[str] = []
    for idx, m in enumerate(re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, flags=re.DOTALL)):
        if idx >= MAX_PDF_STREAMS:
            break
        raw_stream = m.group(1)
        try:
            decomp = zlib.decompressobj()
            decoded_stream = decomp.decompress(raw_stream, MAX_PDF_STREAM_BYTES)
        except zlib.error:
            decoded_stream = raw_stream[:MAX_PDF_STREAM_BYTES]
        for lit in re.findall(rb"\(([^()\\]{2,200})\)", decoded_stream):
            txt = lit.decode("utf-8", errors="ignore").strip()
            if txt and any(ch.isalnum() for ch in txt):
                chunks.append(txt)
        if sum(len(c) for c in chunks) > MAX_DOC_TEXT_CHARS:
            break
    return " ".join(chunks)


def extract_document_text(data: bytes, filename: str, mime_type: str = "") -> tuple[str, str]:
    """Extract and secret-scrub plain text from an allowlisted Telegram document."""
    clean_name = Path(filename or "file.txt").name
    if clean_name.lower().startswith(".env") or clean_name.lower().endswith((".pem", ".key")):
        return "", "Rejected sensitive credential/key filename."
    ext = Path(clean_name).suffix.lower()
    if ext not in ALLOWED_DOC_EXTS:
        return "", f"Unsupported document type '{ext or mime_type or 'unknown'}'. Allowed: text, markdown, code, json, csv, pdf."
    if len(data) > MAX_DOCUMENT_BYTES:
        return "", f"Document exceeds {MAX_DOCUMENT_BYTES // (1024 * 1024)} MiB limit."

    if ext == ".pdf" or mime_type == "application/pdf":
        raw_text = _extract_pdf_text_fallback(data)
        if not raw_text.strip():
            return "", "Could not extract text from PDF (scanned image PDF or unsupported encoding)."
    else:
        if b"\x00" in data[:8192]:
            return "", "Rejected binary payload disguised as text document."
        raw_text = data.decode("utf-8", errors="replace")

    cleaned = redact_secrets_in_text(raw_text.replace("\x00", "")).strip()
    if len(cleaned) > MAX_DOC_TEXT_CHARS:
        cleaned = cleaned[:MAX_DOC_TEXT_CHARS] + f"\n...[truncated {len(cleaned) - MAX_DOC_TEXT_CHARS} chars]"
    return cleaned, ""


async def transcribe_telegram_voice(
    client: httpx.AsyncClient,
    brain_api_url: str,
    audio_bytes: bytes,
    filename: str = "voice.ogg",
) -> tuple[str, str]:
    """Transcribe an inbound Telegram voice note via `hu.ma.n` (`audio.listen`) or local Speaches STT."""
    if not audio_bytes:
        return "", "Empty audio payload."
    if len(audio_bytes) > MAX_VOICE_BYTES:
        return "", "Voice note exceeds 10 MiB limit."

    # 1. Preferred: invoke attached vo.ic.e organ via br.ai.n -> hu.ma.n RPC
    try:
        b64 = base64.b64encode(audio_bytes).decode("ascii")
        resp = await client.post(
            f"{brain_api_url}/api/v1/control/body/invoke",
            json={
                "capability": "audio.listen",
                "payload": {"wav_b64": b64, "filename": filename, "claimed_speaker_score": 1.0},
                "timeout_s": 45.0,
            },
            timeout=50.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            out = data.get("output") if isinstance(data.get("output"), dict) else data
            text = str(out.get("text", "")).strip()
            if text:
                return text, ""
            if out.get("filtered_hallucination"):
                return "", "No clear speech detected in voice note."
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("Body audio.listen unavailable (%s); trying direct Speaches fallback.", exc)

    # 2. Direct local Speaches / OpenAI-compatible STT fallback (useful on standalone Pi)
    stt_base = (os.getenv("VOICE_STT_URL") or os.getenv("SPEACHES_URL") or "http://127.0.0.1:8002").rstrip("/")
    stt_model = os.getenv("VOICE_STT_MODEL", "Systran/faster-whisper-small")
    try:
        r_stt = await client.post(
            f"{stt_base}/v1/audio/transcriptions",
            data={"model": stt_model},
            files={"file": (filename or "voice.ogg", audio_bytes, "audio/ogg")},
            timeout=45.0,
        )
        if r_stt.status_code == 200:
            text = str((r_stt.json() or {}).get("text", "")).strip()
            if text:
                return text, ""
            return "", "Transcription returned empty text."
        return "", f"STT backend returned HTTP {r_stt.status_code}."
    except (httpx.HTTPError, ValueError) as exc:
        return "", redact_secrets_in_text(
            f"Voice STT unavailable (vo.ic.e organ not attached and {stt_base} unreachable: {exc})."
        )


async def synthesize_telegram_voice(
    client: httpx.AsyncClient,
    brain_api_url: str,
    text: str,
    *,
    language: str = "auto",
) -> bytes | None:
    """Synthesize a concise voice note reply via `hu.ma.n` (`audio.speak`)."""
    clean = (text or "").strip()
    if not clean:
        return None
    try:
        resp = await client.post(
            f"{brain_api_url}/api/v1/control/body/invoke",
            json={
                "capability": "audio.speak",
                "payload": {"text": clean[:1200], "language": language},
                "timeout_s": 30.0,
            },
            timeout=35.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            out = data.get("output") if isinstance(data.get("output"), dict) else data
            b64 = str(out.get("audio_b64", "")).strip()
            if b64:
                return base64.b64decode(b64)
    except (httpx.HTTPError, ValueError):
        pass
    return None


def pick_vision_model(
    available_models: list[str],
    current_model: str,
    *,
    vision_flags: dict[str, bool] | None = None,
) -> str:
    """Keep `current_model` if vision-capable, else pick the best available vision model.

    Prefers structured `supports_vision` metadata from `/v1/models` (`models.dev` + local `mmproj`)
    and falls back to `_VISION_MODEL_HINTS` only for models lacking capability metadata.
    """
    flags = vision_flags or {}

    def _known_vision(model_id: str) -> bool | None:
        if model_id in flags:
            return flags[model_id]
        return None

    cur_flag = _known_vision(current_model)
    if cur_flag is True:
        return current_model
    cur_low = (current_model or "").lower()
    if cur_flag is None and any(h in cur_low for h in _VISION_MODEL_HINTS):
        return current_model

    # 1. Explicit structured `supports_vision=True` models (prefer local Vision presets before Paid)
    explicit_vision = [m for m in available_models if _known_vision(m) is True]
    for m in explicit_vision:
        if not m.lower().startswith("paid:"):
            return m
    if explicit_vision:
        return explicit_vision[0]

    # 2. Fallback substring hints strictly on models without `supports_vision=False`
    for m in available_models:
        if _known_vision(m) is False:
            continue
        if "vision" in m.lower():
            return m
    for m in available_models:
        if _known_vision(m) is False:
            continue
        if any(h in m.lower() for h in _VISION_MODEL_HINTS):
            return m
    return current_model


def is_forwarded_message(msg: dict[str, Any]) -> bool:
    """Return True when a Telegram message was forwarded from another user/channel (untrusted provenance)."""
    return any(
        msg.get(k) is not None
        for k in ("forward_origin", "forward_from", "forward_from_chat", "forward_sender_name", "forward_date")
    )
