"""Settings for the new-or-seen service, read once from the environment.

The two you are most likely to change are at the top: which matcher decides
"close enough", and which Claude model settles the cases it is unsure of.
Set them with environment variables, or edit the defaults here.
"""
import os

# Which matcher compares an incoming template with stored ones. Any name in
# regex/matchers.py THRESHOLDS: char_3gram (default), word_ngram, fuzzy_edit,
# fuzzy_set, tfidf. "encoder" also works but needs fastembed installed.
MATCHER = os.environ.get("MATCHER", "char_3gram")

# The model asked when the matcher is unsure.
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
CLAUDE_EFFORT = os.environ.get("CLAUDE_EFFORT", "medium")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

# "Unsure" is within BAND of the matcher's threshold. Above it the line takes
# the label of its nearest stored template; below it, nothing is close, so it
# is new. 0.10 around char_3gram's 0.85 was the best setting on loghub.
BAND = float(os.environ.get("BAND", "0.10"))
# Stored templates pulled from Postgres per line (pg_trgm), and shown to Claude.
NEIGHBOURS = int(os.environ.get("NEIGHBOURS", "20"))
# At most this many Claude calls per request; the rest are reported as new
# with path "unsure_no_budget", so a burst of new logs cannot run up a bill.
MAX_CLAUDE_CALLS = int(os.environ.get("MAX_CLAUDE_CALLS", "40"))
CLAUDE_WORKERS = int(os.environ.get("CLAUDE_WORKERS", "8"))

# The "new" cache lasts this long. After that a new template is promoted to
# seen: new today, normal tomorrow.
NEW_TTL_HOURS = float(os.environ.get("NEW_TTL_HOURS", "24"))

# Postgres with pg_trgm (a standard contrib extension, no pgvector needed).
DATABASE_URL = os.environ.get("DATABASE_URL", "")
# Callers send this in X-Api-Key. Connection strings travel in each request.
API_KEY = os.environ.get("NEWCHECK_API_KEY", "")

# Prices per million tokens, for the cost shown in each response.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0)}

SERVICE_VERSION = "0.1.0"
