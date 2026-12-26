"""Ways to score how alike two masked templates are, from 0 to 1.

Every matcher sees the same input: templates from sre_mask.mask, no Drain3.
THRESHOLDS are the "variant" cut-offs, chosen before the evaluation from
common practice, not tuned on it.
"""
import math
import re
from collections import Counter

import numpy as np
from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

THRESHOLDS = {
    "tfidf": 0.80,        # logwatch's LOGWATCH_SIMILAR
    "word_ngram": 0.50,   # Jaccard over words and word pairs
    "char_3gram": 0.85,   # cosine over character triples
    "fuzzy_edit": 0.80,   # word-level edit distance
    "fuzzy_set": 0.85,    # rapidfuzz token_set_ratio
    "encoder": 0.90,      # bge-small cosine
}
NAMES = list(THRESHOLDS)


def words(t: str) -> list[str]:
    # Placeholders, words and numbers. Numbers stay: 500 is not 200.
    return re.findall(r"<\w+>|[a-z]+|\d+", t.lower())


def word_grams(t: str) -> list[str]:
    w = words(t)
    return w + [a + " " + b for a, b in zip(w, w[1:])]


def cosine(a: Counter, b: Counter) -> float:
    dot = sum(a[k] * b[k] for k in a if k in b)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def tfidf_scores(query: str, pool: list[str]) -> list[float]:
    """Word and word-pair TF-IDF, weights learned from the pool plus the query."""
    docs = [Counter(word_grams(t)) for t in pool + [query]]
    df = Counter(g for d in docs for g in d)
    n = len(docs)
    idf = {g: math.log((1 + n) / (1 + c)) + 1 for g, c in df.items()}
    vecs = [Counter({g: c * idf[g] for g, c in d.items()}) for d in docs]
    return [cosine(vecs[-1], v) for v in vecs[:-1]]


def jaccard(a: str, b: str) -> float:
    x, y = set(word_grams(a)), set(word_grams(b))
    return len(x & y) / len(x | y) if x | y else 0.0


def char_3gram(a: str, b: str) -> float:
    grams = lambda t: Counter(t.lower()[i:i + 3] for i in range(max(1, len(t) - 2)))
    return cosine(grams(a), grams(b))


_encoder = None
_vectors: dict[str, np.ndarray] = {}


def embed(texts: list[str]) -> None:
    global _encoder
    missing = sorted(set(t for t in texts if t not in _vectors))
    if not missing:
        return
    if _encoder is None:
        from fastembed import TextEmbedding
        _encoder = TextEmbedding("BAAI/bge-small-en-v1.5", threads=1)
    for t, v in zip(missing, _encoder.embed(missing, batch_size=32)):
        v = np.asarray(v, dtype=np.float32)
        _vectors[t] = v / (np.linalg.norm(v) or 1.0)


def scores(method: str, query: str, pool: list[str]) -> list[float]:
    """Similarity of query to each template in pool, in pool order."""
    if not pool:
        return []
    if method == "tfidf":
        return tfidf_scores(query, pool)
    if method == "word_ngram":
        return [jaccard(query, t) for t in pool]
    if method == "char_3gram":
        return [char_3gram(query, t) for t in pool]
    if method == "fuzzy_edit":
        q = words(query)
        return [Levenshtein.normalized_similarity(q, words(t)) for t in pool]
    if method == "fuzzy_set":
        return [fuzz.token_set_ratio(query, t) / 100.0 for t in pool]
    if method == "encoder":
        embed(pool + [query])
        q = _vectors[query]
        return [float(np.dot(q, _vectors[t])) for t in pool]
    raise ValueError(f"unknown matcher {method!r}")


def nearest(method: str, query: str, pool: list[str]) -> tuple[float, str]:
    """Best score and its template. Ties go to the alphabetically first."""
    pool = sorted(pool)
    s = scores(method, query, pool)
    if not s:
        return 0.0, ""
    i = max(range(len(s)), key=lambda i: (round(s[i], 4), -i))
    return round(s[i], 4), pool[i]
