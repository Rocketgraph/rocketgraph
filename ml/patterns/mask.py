"""Masking, version 2.

Starts from ml/core/mask.py (left unchanged) and adds what it missed in real
logs:

  - prefixed ids such as ch_9f2a1c, ord_3c77e0, cart_8d1e2f, u_1842
  - e-mail addresses
  - numbers inside paths, such as /product/123
  - key=123 style numbers

Short numbers on their own (1 to 3 digits) are kept on purpose: HTTP status
codes like 200 and 500 must stay visible, or a 500 looks like a 200.
"""
import re

MASK_VERSION = "v2"

# Order matters: the specific shapes go first, so a UUID is not eaten by the
# hex rule and a URL is not split by the path rule.
MASKS = [
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<UUID>"),
    (re.compile(r"https?://\S+"), "<URL>"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<EMAIL>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b"), "<IP>"),
    (re.compile(r"\b[A-Za-z]{1,12}_[A-Za-z0-9]{4,}\b"), "<ID>"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?Z?)?\b"), "<DATE>"),
    (re.compile(r"\b\d+(?:\.\d+)?(?:ms|us|µs|ns|s|m|h)\b"), "<DUR>"),
    (re.compile(r"\b[0-9a-f]{7,64}\b", re.I), "<HEX>"),
    (re.compile(r"\b\d+\.\d+\b"), "<FLOAT>"),
    (re.compile(r"/\d+\b"), "/<NUM>"),
    (re.compile(r"=\d+\b"), "=<NUM>"),
    (re.compile(r"\b\d{4,}\b"), "<NUM>"),
]


def mask(message: str) -> str:
    for pattern, placeholder in MASKS:
        message = pattern.sub(placeholder, message)
    return message
