"""Fuzzy string similarity between two templates, from 0 to 1. No model.

Three ways, all from rapidfuzz and all deterministic:

  token_edit   edit distance counted in whole words: how many words must be
               inserted, removed or swapped to turn one template into the
               other, divided by the longer one's length. The default, because
               a template is a sequence of words and placeholders.
  char         the same, counted in characters (classic Levenshtein ratio).
  token_set    rapidfuzz's token_set_ratio: word overlap that ignores order
               and duplicates.
"""
from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

METHODS = ("token_edit", "char", "token_set")


def similarity(a: str, b: str, method: str = "token_edit") -> float:
    if method == "token_edit":
        return Levenshtein.normalized_similarity(a.split(), b.split())
    if method == "char":
        return Levenshtein.normalized_similarity(a, b)
    if method == "token_set":
        return fuzz.token_set_ratio(a, b) / 100.0
    raise ValueError(f"unknown fuzzy method {method!r}")
