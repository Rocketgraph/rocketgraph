"""The encoder: template text in, a 384-number vector out.

BAAI/bge-small-en-v1.5 run through fastembed (ONNX Runtime, CPU, no torch).
It is a fixed function of the text: it learns nothing from what it embeds,
so one copy serves every account.
"""
import hashlib
from collections import OrderedDict

import numpy as np

import settings

_model = None
# Vectors by a hash of the text. Safe to share across accounts: the same text
# always gives the same vector, and the cache holds no text.
_cache: "OrderedDict[str, np.ndarray]" = OrderedDict()
CACHE_SIZE = 50_000


def model():
    global _model
    if _model is None:
        from fastembed import TextEmbedding
        _model = TextEmbedding(settings.ENCODER_MODEL, cache_dir=settings.MODEL_DIR, threads=1)
    return _model


def embed(texts: list[str]) -> list[np.ndarray]:
    """One unit-length float32 vector per text, in the same order."""
    keys = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
    missing = sorted({k: t for k, t in zip(keys, texts) if k not in _cache}.items())
    if missing:
        # Fixed order and one thread, so the numbers never depend on batching.
        vectors = list(model().embed([t for _, t in missing], batch_size=32))
        for (k, _), v in zip(missing, vectors):
            v = np.asarray(v, dtype=np.float32)
            _cache[k] = v / (np.linalg.norm(v) or 1.0)
            if len(_cache) > CACHE_SIZE:
                _cache.popitem(last=False)
    return [_cache[k] for k in keys]


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))
