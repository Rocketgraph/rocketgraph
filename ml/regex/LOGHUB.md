# Near-twin events in LogPAI loghub (2k samples, 16 systems)

Data: github.com/logpai/loghub, cloned locally; point `LOGHUB_DIR` at the clone.
Ground truth = the labelled EventId per line (1,363 templates, 32,000 lines).
Run: `.venv/bin/python loghub_edges.py` (writes loghub_swaps.tsv), then `.venv/bin/python loghub_tag.py`.

Pairs of *different* labelled events in the same system whose templates differ by:

| edit | pairs |
|---|---|
| one word swapped (templates of 3+ words) | 202 |
| two words swapped (4+ words) | 89 |
| only words added | 20 |
| a negation/failure word added | 1 |

One-word swaps, hand-tagged (loghub_tag.py), and how many each method wrongly merges:

| tag | pairs | drain3 | regex | tfidf | word_ngram | char_3gram | fuzzy_edit | fuzzy_set | encoder |
|---|---|---|---|---|---|---|---|---|---|
| flip (state/outcome) | 63 | 44 | 0 | 25 | 51 | 48 | 46 | 59 | 55 |
| value (different thing) | 137 | 48 | 0 | 14 | 50 | 40 | 40 | 86 | 41 |
| noise | 2 | 2 | 0 | 2 | 2 | 2 | 2 | 2 | 2 |

Flips touch 91 templates and 1,115 of 32,000 lines, in 9 of 16 systems.
The regex masker merges nothing, but splits: 3,596 groups vs 1,363 labelled (2.6x).

Caveats: 2k-line samples only; the original loghub 2k labels have known errors;
pairs inflate inside families (3 Zookeeper states give many pairs).
