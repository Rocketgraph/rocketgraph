"""Settings for the patterns service, read once from the environment.

Every number that changes a verdict lives here, so a response can name the
exact settings it was made with (see VERSIONS in pipeline.py).
"""
import os

# Postgres with the pgvector extension. The service keeps one table there,
# ml_patterns, and nothing else.
DATABASE_URL = os.environ.get("DATABASE_URL", "")

# Callers must send this in the X-Api-Key header. Connection strings for the
# customer's log store travel in each request, so the API is never open.
API_KEY = os.environ.get("PATTERNS_API_KEY", "")

# The encoder. A fixed, published model with no training of ours.
ENCODER_MODEL = os.environ.get("ENCODER_MODEL", "BAAI/bge-small-en-v1.5")
# Where the model files live. The Docker image downloads them at build time,
# so the running service never needs to reach Hugging Face.
MODEL_DIR = os.environ.get("MODEL_DIR", "") or None
EMBED_DIM = 384

# A new template at least this similar to a known one (same service and
# level) is a variant of it, not a new pattern.
VARIANT_THRESHOLD = float(os.environ.get("VARIANT_THRESHOLD", "0.90"))

# Drain3: how alike two lines must be, position by position, to share a template.
DRAIN_SIM_TH = float(os.environ.get("DRAIN_SIM_TH", "0.5"))
DRAIN_DEPTH = int(os.environ.get("DRAIN_DEPTH", "4"))

# Most lines read from the source in one request.
MAX_LINES = int(os.environ.get("MAX_LINES", "20000"))
# Lines per Loki request. Loki's own default cap is 5000.
LOKI_PAGE = int(os.environ.get("LOKI_PAGE", "5000"))
HTTP_TIMEOUT = float(os.environ.get("HTTP_TIMEOUT", "30"))

SERVICE_VERSION = "0.1.0"
