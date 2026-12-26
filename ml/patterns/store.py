"""The service's memory: one row per template an account has ever shown us,
with its vector, in Postgres with pgvector.

Every query filters on org_id and project. There is no function here that
reads without them.
"""
import time

import psycopg
from psycopg.rows import dict_row

import settings

SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS ml_patterns (
  org_id      TEXT NOT NULL,
  project     TEXT NOT NULL,
  key         TEXT NOT NULL,
  service     TEXT NOT NULL,
  level       TEXT NOT NULL,
  template    TEXT NOT NULL,
  embedding   vector({settings.EMBED_DIM}) NOT NULL,
  model       TEXT NOT NULL,
  variant_of  TEXT NOT NULL DEFAULT '',
  first_seen  BIGINT NOT NULL,
  last_seen   BIGINT NOT NULL,
  seen        BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (org_id, project, key)
);
CREATE INDEX IF NOT EXISTS ml_patterns_scope ON ml_patterns (org_id, project, service, level);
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


def as_vector(v) -> str:
    # pgvector's text form. Six decimals keep it exact to float32 precision.
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


def known_keys(conn, org_id: str, project: str, keys: list[str]) -> set[str]:
    rows = conn.execute(
        "SELECT key FROM ml_patterns WHERE org_id = %s AND project = %s AND key = ANY(%s)",
        (org_id, project, keys)).fetchall()
    return {r["key"] for r in rows}


def nearest(conn, org_id: str, project: str, service: str, level: str, vector) -> dict | None:
    """The closest known template of the same service and level, or None."""
    v = as_vector(vector)
    return conn.execute(
        "SELECT key, template, round((1 - (embedding <=> %s::vector))::numeric, 4)::float AS similarity "
        "FROM ml_patterns WHERE org_id = %s AND project = %s AND service = %s AND level = %s "
        "ORDER BY embedding <=> %s::vector, key LIMIT 1",
        (v, org_id, project, service, level, v)).fetchone()


def count(conn, org_id: str, project: str) -> int:
    return conn.execute("SELECT count(*) AS n FROM ml_patterns WHERE org_id = %s AND project = %s",
                        (org_id, project)).fetchone()["n"]


def touch(conn, org_id: str, project: str, seen: dict[str, int]) -> None:
    now = int(time.time())
    for key, n in seen.items():
        conn.execute("UPDATE ml_patterns SET last_seen = %s, seen = seen + %s "
                     "WHERE org_id = %s AND project = %s AND key = %s", (now, n, org_id, project, key))


def add(conn, org_id: str, project: str, p: dict, vector, variant_of: str) -> None:
    now = int(time.time())
    conn.execute(
        "INSERT INTO ml_patterns (org_id, project, key, service, level, template, embedding, model, "
        "variant_of, first_seen, last_seen, seen) VALUES (%s,%s,%s,%s,%s,%s,%s::vector,%s,%s,%s,%s,%s) "
        "ON CONFLICT (org_id, project, key) DO NOTHING",
        (org_id, project, p["key"], p["service"], p["level"], p["template"], as_vector(vector),
         settings.ENCODER_MODEL, variant_of, now, now, p["count"]))


def forget(conn, org_id: str, project: str) -> int:
    return conn.execute("DELETE FROM ml_patterns WHERE org_id = %s AND project = %s",
                        (org_id, project)).rowcount
