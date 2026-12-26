"""Where the log lines come from. The caller sends the connection in each
request; nothing here is stored.

Source shapes (the "source" object of a request):

  {"type": "grafana", "url": "...", "token": "...", "loki_uid": "...", "query": "{service_name=~\".+\"}"}
      Loki through Grafana's data source proxy, with a Grafana service
      account token. This is how Rocketgraph already reads Grafana customers.

  {"type": "loki", "url": "...", "token": "...", "user": "...", "tenant": "...", "query": "..."}
      Loki directly. token alone is sent as Bearer; user plus token as basic
      auth (Grafana Cloud); tenant becomes X-Scope-OrgID.

  {"type": "file", "path": "/data/app.log", "service": "..."}
      A log file on the service's own disk, read by the existing
      ml/connectors/file.py.

  {"type": "lines", "lines": [{"message": "...", "service": "...", "level": "..."}]}
      Lines sent inline. For tests and for pasting a sample.

Every row comes back as {"message", "service", "level"}.
"""
import os
import re
import sys

import httpx

import settings

LEVELS = {"warning": "warn", "err": "error", "critical": "error", "crit": "error",
          "fatal": "error", "emerg": "error", "alert": "error", "trace": "debug",
          "notice": "info", "informational": "info"}
LEVEL_IN_LINE = re.compile(r"\b(debug|info|warn(?:ing)?|error|err|crit(?:ical)?|fatal|trace)\b", re.I)
SERVICE_LABELS = ("service_name", "service", "app", "container", "job")
LEVEL_LABELS = ("detected_level", "severity_text", "level", "severity", "log_level")


class SourceError(Exception):
    """The source could not be read. The message is safe to show the caller."""


def normal_level(value: str) -> str:
    value = (value or "").strip().lower()
    if not value:
        return ""
    return LEVELS.get(value, value)


def level_of(labels: dict, line: str) -> str:
    for key in LEVEL_LABELS:
        level = normal_level(labels.get(key, ""))
        if level:
            return level
    found = LEVEL_IN_LINE.search(line)
    if found:
        return normal_level(found.group(1))
    return "info"


def service_of(labels: dict) -> str:
    for key in SERVICE_LABELS:
        if labels.get(key):
            return labels[key]
    return "unknown"


def read(source: dict, start: int, end: int, limit: int) -> list[dict]:
    kind = source.get("type")
    limit = min(limit or settings.MAX_LINES, settings.MAX_LINES)
    if kind == "grafana":
        return read_grafana(source, start, end, limit)
    if kind == "loki":
        return read_loki(source, start, end, limit)
    if kind == "file":
        return read_file(source, limit)
    if kind == "lines":
        return read_inline(source, limit)
    raise SourceError(f"unknown source type {kind!r}; use grafana, loki, file or lines")


def read_inline(source: dict, limit: int) -> list[dict]:
    rows = []
    for item in (source.get("lines") or [])[:limit]:
        if isinstance(item, str):
            item = {"message": item}
        message = str(item.get("message") or "")
        if not message:
            continue
        rows.append({"message": message,
                     "service": str(item.get("service") or "unknown"),
                     "level": normal_level(item.get("level", "")) or level_of({}, message)})
    return rows


def read_file(source: dict, limit: int) -> list[dict]:
    # The existing file connector already understands JSON, CSV and plain
    # text exports. It lives one folder up and is used as it is.
    here = os.path.dirname(os.path.abspath(__file__))
    parent = os.path.dirname(here)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    from connectors import file as file_connector
    try:
        rows = file_connector.fetch_logs(source, max_rows=limit)
    except RuntimeError as e:
        raise SourceError(str(e))
    return [{"message": r["message"], "service": r.get("service") or "unknown",
             "level": normal_level(r.get("level", "")) or "info"} for r in rows]


def read_grafana(source: dict, start: int, end: int, limit: int) -> list[dict]:
    url = (source.get("url") or "").rstrip("/")
    token = source.get("token") or ""
    if not url or not token:
        raise SourceError("grafana source needs url and token")
    headers = {"Authorization": f"Bearer {token}"}
    uid = source.get("loki_uid") or find_loki_uid(url, headers)
    base = f"{url}/api/datasources/proxy/uid/{uid}"
    return read_loki_api(base, headers, source.get("query") or "", start, end, limit)


def find_loki_uid(url: str, headers: dict) -> str:
    try:
        r = httpx.get(f"{url}/api/frontend/settings", headers=headers, timeout=settings.HTTP_TIMEOUT)
    except httpx.HTTPError as e:
        raise SourceError(f"could not reach Grafana: {type(e).__name__}")
    if r.status_code in (401, 403):
        raise SourceError("Grafana refused the token")
    if r.status_code != 200:
        raise SourceError(f"Grafana answered {r.status_code}")
    for ds in (r.json().get("datasources") or {}).values():
        if ds.get("type") == "loki":
            return ds.get("uid") or ""
    raise SourceError("this Grafana has no Loki data source")


def read_loki(source: dict, start: int, end: int, limit: int) -> list[dict]:
    url = (source.get("url") or "").rstrip("/")
    if not url:
        raise SourceError("loki source needs url")
    headers = {}
    auth = None
    if source.get("user") and source.get("token"):
        auth = (source["user"], source["token"])
    elif source.get("token"):
        headers["Authorization"] = f"Bearer {source['token']}"
    if source.get("tenant"):
        headers["X-Scope-OrgID"] = source["tenant"]
    return read_loki_api(url, headers, source.get("query") or "", start, end, limit, auth)


def read_loki_api(base: str, headers: dict, query: str, start: int, end: int,
                  limit: int, auth=None) -> list[dict]:
    """Read the window oldest first, page by page, until it ends or the limit."""
    queries = [query] if query else [f'{{{label}=~".+"}}' for label in SERVICE_LABELS]
    for q in queries:
        rows = read_pages(base, headers, q, start, end, limit, auth)
        # With no query given, the first label that matches anything wins.
        if rows or query:
            return rows
    return []


def read_pages(base, headers, query, start, end, limit, auth) -> list[dict]:
    rows: list[dict] = []
    cursor = start * 10**9
    end_ns = end * 10**9
    with httpx.Client(timeout=settings.HTTP_TIMEOUT, headers=headers, auth=auth) as client:
        while len(rows) < limit and cursor < end_ns:
            params = {"query": query, "start": str(cursor), "end": str(end_ns),
                      "limit": str(min(settings.LOKI_PAGE, limit - len(rows))),
                      "direction": "forward"}
            try:
                r = client.get(f"{base}/loki/api/v1/query_range", params=params)
            except httpx.HTTPError as e:
                raise SourceError(f"could not reach Loki: {type(e).__name__}")
            if r.status_code in (401, 403):
                raise SourceError("Loki refused the credentials")
            if r.status_code != 200:
                raise SourceError(f"Loki answered {r.status_code}: {r.text[:200]}")
            page = []
            for stream in r.json().get("data", {}).get("result") or []:
                labels = stream.get("stream") or {}
                for ts, line in stream.get("values") or []:
                    page.append((int(ts), line, labels))
            if not page:
                break
            page.sort(key=lambda p: p[0])
            for ts, line, labels in page:
                rows.append({"message": line, "service": service_of(labels), "level": level_of(labels, line)})
            if len(page) < int(params["limit"]):
                break
            # Next page starts just after the newest line read.
            cursor = page[-1][0] + 1
    return rows[:limit]
