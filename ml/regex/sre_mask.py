"""Hand-written masking for the things that vary between two log lines that
mean the same thing. The masked line *is* the template: no Drain3, no
clustering, so two lines are only merged when they are equal after masking.

The rule of thumb: mask what identifies one request, one host or one moment;
keep what describes what happened. So HTTP status codes, exit codes, signals,
log words and quoted error text stay; ids, times, addresses, sizes and
counts go.
"""
import re

MASK_VERSION = "sre-v1"

# Words that look like ids (letters and digits) but are vocabulary.
VOCAB = {"sha256", "sha512", "sha1", "md5", "base64", "utf8", "utf16", "x86_64", "arm64", "amd64",
         "ipv4", "ipv6", "http2", "http3", "int32", "int64", "uint32", "uint64", "float32", "float64",
         "oauth2", "s3", "ec2", "k8s", "tls1", "h2c", "p99", "p95", "p50", "log4j", "x509"}

# Numbers right after these words are kept: they say what happened.
KEEP_AFTER = re.compile(r"(?:status|code|exit|exited|signal|errno|http|sig|returned|rc)[\s=:_]*$", re.I)

RULES = [
    # Times. Whole timestamps first, then bare dates and clock times.
    (r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b", "<TS>"),
    (r"\b\d{2}/[A-Z][a-z]{2}/\d{4}:\d{2}:\d{2}:\d{2}(?: [+-]\d{4})?", "<TS>"),          # nginx / apache
    (r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +\d{1,2} \d{2}:\d{2}:\d{2}\b", "<TS>"),  # syslog
    (r"\b\d{4}-\d{2}-\d{2}\b", "<DATE>"),
    (r"\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b", "<TIME>"),
    # Tokens and addresses.
    (r"\beyJ[\w-]+\.[\w-]+\.[\w-]+", "<JWT>"),
    (r"\b[a-z][a-z0-9+.-]*://[^\s\"'<>]+", "<URL>"),
    (r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b", "<EMAIL>"),
    (r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "<UUID>"),
    (r"\barn:aws[\w-]*:[^\s\"']+", "<ARN>"),
    (r"\b(?:i|vol|sg|subnet|vpc|ami|eni|snap|igw|nat|rtb|eipalloc)-[0-9a-f]{8,17}\b", "<AWSID>"),
    # Kubernetes pod names: deployment-<replicaset hash>-<pod suffix>.
    (r"\b[a-z0-9]+(?:-[a-z0-9]+)*-[a-z0-9]{8,10}-[a-z0-9]{5}\b", "<POD>"),
    (r"\bip-\d{1,3}-\d{1,3}-\d{1,3}-\d{1,3}\b", "<HOST>"),                           # EC2 host names
    (r"\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", "<MAC>"),
    (r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b", "<IP>"),
    # IPv6: eight groups, or fewer with "::". Clock times are already gone.
    (r"(?<![\w:])(?=[0-9a-f:]*::|(?:[0-9a-f]{1,4}:){7})[0-9a-f:]{2,39}[0-9a-f](?![\w:])", "<IP>"),
    (r"\b0x[0-9a-f]+\b", "<HEX>"),
    # Hex ids: trace ids, span ids, git shas, hashes. Needs a digit and a letter.
    (r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b", "<HEX>"),
    # Base64 blobs: 20+ characters mixing upper case, lower case and digits
    # (a URL path has no upper case, so it is left for the path rules).
    (r"(?<![\w/])(?=[A-Za-z0-9+/]*[A-Z])(?=[A-Za-z0-9+/]*[a-z])(?=[A-Za-z0-9+/]*\d)[A-Za-z0-9+/]{20,}={0,2}", "<B64>"),
    # Prefixed ids such as ch_9f2a1c, ord_3c77e0, u_7: a prefix, then
    # something with a digit in it. new_checkout_banner has none, so it stays.
    (r"\b[A-Za-z]{1,12}_(?=[A-Za-z0-9]*\d)[A-Za-z0-9]+\b", "<ID>"),
    # Values in query strings.
    (r"([?&][\w.-]+=)[^&\s\"']+", r"\1<V>"),
    # Quantities with units.
    (r"\bv?\d+\.\d+\.\d+(?:[-+][\w.]+)?\b", "<VER>"),
    (r"\b\d+(?:\.\d+)?\s?(?:[KMGTP]i?B|bytes|B)\b", "<SIZE>"),
    (r"\b\d+(?:\.\d+)?(?:h|m|s|ms|us|µs|ns)(?:\d+(?:\.\d+)?(?:h|m|s|ms|us|µs|ns))*\b", "<DUR>"),
    (r"\b\d+(?:\.\d+)?\s(?:seconds|secs|sec|minutes|mins|min|hours|hrs|milliseconds)\b", "<DUR>"),
    (r"-?\b\d+(?:\.\d+)?%", "<PCT>"),
    (r"(?<!HTTP/)-?\b\d+\.\d+\b", "<FLOAT>"),
]
CASE_SENSITIVE = ("[A-Z][a-z]{2}", "(?=[A-Za-z0-9+/]*[A-Z])")   # month names, base64
RULES = [(re.compile(p, 0 if any(c in p for c in CASE_SENSITIVE) else re.I), r) for p, r in RULES]

MIXED = re.compile(r"\b(?=\w*\d)(?=\w*[A-Za-z])\w{6,}\b")
NUMBER = re.compile(r"(?<!HTTP/)(?<!HTTP/\d\.)\b\d+\b")   # the protocol version stays


def _mixed(m):
    word = m.group(0)
    if word.lower() in VOCAB or word.startswith("<"):
        return word
    return "<ID>"


def _number(m):
    text = m.string
    digits = m.group(0)
    if KEEP_AFTER.search(text[max(0, m.start() - 12):m.start()]):
        return digits
    # Numbers inside a path or after "=" are ids or amounts.
    before = text[m.start() - 1] if m.start() else ""
    if before in "/=":
        return "<NUM>"
    # HTTP status codes stay: 200 and 500 must never look the same.
    if len(digits) == 3 and digits[0] in "12345":
        return digits
    if KEEP_AFTER.search(text[max(0, m.start() - 12):m.start()]):
        return digits
    return "<NUM>"


def mask(line: str) -> str:
    for pattern, placeholder in RULES:
        line = pattern.sub(placeholder, line)
    line = MIXED.sub(_mixed, line)
    line = NUMBER.sub(_number, line)
    return re.sub(r"\s+", " ", line).strip()
