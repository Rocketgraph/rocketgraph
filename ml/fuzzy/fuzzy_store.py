"""The fuzzy service's memory: one row per template an account has shown it.
Plain Postgres, no vectors. Its own table, so it never mixes with the
encoder service's ml_patterns.

Every query filters on org_id and project.
"""
import time

import psycopg
from psycopg.rows import dict_row

import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS ml_fuzzy_patterns (
  org_id      TEXT NOT NULL,
  project     TEXT NOT NULL,
  key         TEXT NOT NULL,
  service     TEXT NOT NULL,
  level       TEXT NOT NULL,
  template    TEXT NOT NULL,
  variant_of  TEXT NOT NULL DEFAULT '',
  first_seen  BIGINT NOT NULL,
  last_seen   BIGINT NOT NULL,
  seen        BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (org_id, project, key)
);
CREATE INDEX IF NOT EXISTS ml_fuzzy_patterns_scope ON ml_fuzzy_patterns (org_id, project, service, level);
"""

_ready = False


def connect():
    global _ready
    if not settings.DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    conn = psycopg.connect(settings.DATABASE_URL, row_factory=dict_row, autocommit=True)
    if not _ready:
        conn.execute(SCHEMA)
        _ready = True
    return conn


def known_keys(conn, org_id, project, keys):
    rows = conn.execute("SELECT key FROM ml_fuzzy_patterns WHERE org_id = %s AND project = %s AND key = ANY(%s)",
                        (org_id, project, keys)).fetchall()
    return {r["key"] for r in rows}


def candidates(conn, org_id, project, service, level):
    """Every stored template of this service and level, in a fixed order."""
    return conn.execute("SELECT key, template FROM ml_fuzzy_patterns "
                        "WHERE org_id = %s AND project = %s AND service = %s AND level = %s ORDER BY key",
                        (org_id, project, service, level)).fetchall()


def count(conn, org_id, project):
    return conn.execute("SELECT count(*) AS n FROM ml_fuzzy_patterns WHERE org_id = %s AND project = %s",
                        (org_id, project)).fetchone()["n"]


def touch(conn, org_id, project, seen):
    now = int(time.time())
    for key, n in seen.items():
        conn.execute("UPDATE ml_fuzzy_patterns SET last_seen = %s, seen = seen + %s "
                     "WHERE org_id = %s AND project = %s AND key = %s", (now, n, org_id, project, key))


def add(conn, org_id, project, p, variant_of):
    now = int(time.time())
    conn.execute("INSERT INTO ml_fuzzy_patterns (org_id, project, key, service, level, template, variant_of, "
                 "first_seen, last_seen, seen) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                 "ON CONFLICT (org_id, project, key) DO NOTHING",
                 (org_id, project, p["key"], p["service"], p["level"], p["template"], variant_of, now, now, p["count"]))


def forget(conn, org_id, project):
    return conn.execute("DELETE FROM ml_fuzzy_patterns WHERE org_id = %s AND project = %s",
                        (org_id, project)).rowcount
