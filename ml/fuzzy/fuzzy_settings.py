"""Settings for the fuzzy service. Database, key and line limits are shared
with the patterns service (../patterns/settings.py), read as they are."""
import os

FUZZY_METHOD = os.environ.get("FUZZY_METHOD", "token_edit")
# A new template at least this similar to a known one (same service and
# level) is a variant of it. Picked before running the evaluation, not tuned on it.
VARIANT_THRESHOLD = float(os.environ.get("FUZZY_VARIANT_THRESHOLD", "0.80"))
SERVICE_VERSION = "0.1.0"
