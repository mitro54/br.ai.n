"""CPU-only local embedding backends for hybrid FTS5 + semantic search (`cortex.hippocampus.embeddings`).

Uses `fastembed` (ONNX Runtime, strictly `CPUExecutionProvider`, 0 MiB GPU VRAM) with
`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (50+ languages, downloaded once on first use)
when installed via `uv sync --extra semantic`, and falls back seamlessly to a deterministic
zero-dependency multilingual character-ngram + word-hash embedder when offline or on lightweight Pi nodes.
"""

from __future__ import annotations

import array
import hashlib
import logging
import math
import os
import re
from typing import Protocol

logger = logging.getLogger("Bob-Embeddings")

_WORD_RE = re.compile(r"\w+", re.UNICODE)
DEFAULT_ONNX_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class EmbeddingBackend(Protocol):
    name: str
    dim: int

    def embed(self, text: str, *, is_query: bool = False) -> list[float]: ...


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    inv = 1.0 / norm
    return [v * inv for v in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=False))


def pack_vector(vec: list[float]) -> bytes:
    arr = array.array("f", vec)
    return arr.tobytes()


def unpack_vector(blob: bytes) -> list[float]:
    arr = array.array("f")
    arr.frombytes(blob)
    return list(arr)


class MultilingualHashEmbedder:
    """Zero-dependency deterministic 384-dim feature-hashing embedder (word stems + char 3/4-grams)."""

    def __init__(self, dim: int = 384) -> None:
        self.name = f"hash-ngram-{dim}"
        self.dim = dim

    def embed(self, text: str, *, is_query: bool = False) -> list[float]:
        _ = is_query
        vec = [0.0] * self.dim
        clean = (text or "").lower().strip()
        if not clean:
            return vec

        features: list[tuple[str, float]] = []
        words = _WORD_RE.findall(clean)
        for w in words[:400]:
            if len(w) < 2:
                continue
            features.append((f"w:{w}", 2.0))
            if len(w) >= 5:
                features.append((f"p:{w[:5]}", 1.2))
            padded = f"<{w}>"
            for n in (3, 4):
                if len(padded) >= n:
                    for i in range(len(padded) - n + 1):
                        features.append((f"g{n}:{padded[i : i + n]}", 0.6))

        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            raw = int.from_bytes(digest, "little")
            idx = raw % self.dim
            sign = 1.0 if ((raw >> 16) & 1) == 0 else -1.0
            vec[idx] += sign * weight

        return _l2_normalize(vec)


class FastEmbedOnnxEmbedder:
    """Pure Python/ONNX CPU-only multilingual embedder (`fastembed`, 0 MiB VRAM, no Ollama required)."""

    def __init__(self, model_name: str | None = None) -> None:
        self.model_name = (model_name or os.getenv("BRAIN_EMBED_MODEL") or DEFAULT_ONNX_MODEL).strip()
        self.name = f"onnx:{self.model_name}"
        self.dim = 384
        self._model = None
        self._failed = False
        self._fallback = MultilingualHashEmbedder(dim=384)

    def _ensure_loaded(self) -> bool:
        if self._model is not None:
            return True
        if self._failed:
            return False
        try:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]

            self._model = TextEmbedding(
                model_name=self.model_name,
                providers=["CPUExecutionProvider"],
            )
            sample = next(iter(self._model.embed(["passage: warmup"])))
            self.dim = len(sample)
            logger.info("Loaded CPU-only ONNX embedder '%s' (dim=%d).", self.model_name, self.dim)
            return True
        except Exception as exc:  # noqa: BLE001
            self._failed = True
            logger.info("ONNX fastembed unavailable (%s); using zero-dependency multilingual hash fallback.", exc)
            return False

    def embed(self, text: str, *, is_query: bool = False) -> list[float]:
        if not self._ensure_loaded() or self._model is None:
            return self._fallback.embed(text, is_query=is_query)
        clean = (text or "").strip()[:2000]
        if "e5" in self.model_name.lower():
            prefix = "query: " if is_query else "passage: "
            prompt = f"{prefix}{clean}"
        else:
            prompt = clean
        vec_raw = next(iter(self._model.embed([prompt])))
        return _l2_normalize([float(x) for x in vec_raw])


_CACHED_EMBEDDER: EmbeddingBackend | None = None


def get_embedder() -> EmbeddingBackend:
    """Return the active process-wide CPU-only embedding backend."""
    global _CACHED_EMBEDDER
    mode = os.getenv("BRAIN_EMBED_BACKEND", "auto").strip().lower()
    if mode in ("hash", "lexical", "offline"):
        return MultilingualHashEmbedder()
    if _CACHED_EMBEDDER is None:
        _CACHED_EMBEDDER = FastEmbedOnnxEmbedder()
    return _CACHED_EMBEDDER


def reset_embedder_cache() -> None:
    global _CACHED_EMBEDDER
    _CACHED_EMBEDDER = None
