"""Local embedders. Memory text is personal data: embeddings are computed on this machine only.

``FastEmbedEmbedder`` (ONNX, no PyTorch) is the real one. ``HashEmbedder`` is a deterministic
feature-hashing vectoriser for tests and explicit offline use; it captures lexical overlap, not
meaning. The two have different ids, so vectors from one are never mixed with the other.
"""

from __future__ import annotations

import hashlib
import math
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from eliza.core.errors import EmbedderUnavailable
from eliza.memory.gate import normalize


class Embedder(Protocol):
    id: str
    dim: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def _unit(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm > 0 else vector


class HashEmbedder:
    id = "hash-v1-256"
    dim = 256

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for token in normalize(text).split():
            features = [f"w:{token}"]
            padded = f"^{token}$"
            features += [f"c:{padded[i : i + 3]}" for i in range(max(1, len(padded) - 2))]
            for feature in features:
                digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
                value = int.from_bytes(digest, "big")
                sign = 1.0 if (value >> 63) & 1 else -1.0
                vector[value % self.dim] += sign
        return _unit(vector)


def fastembed_dim(model_name: str) -> int:
    """Look up the embedding size without loading or downloading the model."""
    from fastembed import TextEmbedding

    for info in TextEmbedding.list_supported_models():
        if info.get("model") == model_name:
            return int(info["dim"])
    raise EmbedderUnavailable(
        f"unsupported fastembed model {model_name!r}; see TextEmbedding.list_supported_models()"
    )


class FastEmbedEmbedder:
    """Loads lazily on first use, only from the local cache unless downloading is allowed."""

    def __init__(self, model_name: str, cache_dir: Path, *, allow_download: bool = False) -> None:
        self.model_name = model_name
        self.id = f"fastembed:{model_name}"
        self.dim = fastembed_dim(model_name)
        self._cache_dir = cache_dir
        self._allow_download = allow_download
        self._model: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        if self._model is not None:
            return self._model
        from fastembed import TextEmbedding

        self._cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._model = TextEmbedding(
                model_name=self.model_name,
                cache_dir=str(self._cache_dir),
                local_files_only=not self._allow_download,
            )
        except Exception as exc:  # noqa: BLE001 - library boundary: surface as a typed error
            raise EmbedderUnavailable(
                f"embedding model {self.model_name!r} is not available locally "
                f"({type(exc).__name__}). Run: eliza memory fetch-model"
            ) from exc
        return self._model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        with self._lock:
            model = self._load()
            try:
                vectors = [_unit([float(x) for x in v]) for v in model.embed(list(texts))]
            except Exception as exc:  # noqa: BLE001 - library boundary
                raise EmbedderUnavailable(f"embedding failed: {type(exc).__name__}") from exc
        for vector in vectors:
            if len(vector) != self.dim:
                raise EmbedderUnavailable(
                    f"model returned dimension {len(vector)}, expected {self.dim}"
                )
        return vectors


def build_embedder(config: Any, data_dir: Path) -> Embedder:
    """``config`` is a ``MemoryConfig``."""
    if config.embedder == "hash":
        return HashEmbedder()
    cache = config.model_cache_dir or (data_dir / "models")
    return FastEmbedEmbedder(
        config.fastembed_model, Path(cache), allow_download=config.allow_model_download
    )
