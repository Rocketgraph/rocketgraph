"""The service's one table: every template an account has shown it.

    verdict   seen | new        new rows expire into seen after NEW_TTL_HOURS
    path      how it was decided the first time (learn, algorithm, claude, ...)

Templates are compared only within the same account, project, service and
level. pg_trgm finds the nearest stored templates; the matcher then scores
them in Python, so the decision is the same matcher whatever index sits
underneath.
"""
import time

import psycopg

import config

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE TABLE IF NOT EXISTS ml_newcheck_templates (
    id          bigserial PRIMARY KEY,
    org_id      text NOT NULL,
    project     text NOT NULL,
    service     text NOT NULL,
    level       text NOT NULL,
    template    text NOT NULL,
    verdict     text NOT NULL,
    path        text NOT NULL,
    score       real,
    nearest     text,
    lines       bigint NOT NULL DEFAULT 0,
    first_seen  bigint NOT NULL,
    last_seen   bigint NOT NULL,
    expires_at  bigint,
    UNIQUE (org_id, project, service, level, template)
);
CREATE INDEX IF NOT EXISTS ml_newcheck_templates_trgm
    ON ml_newcheck_templates USING gin (template gin_trgm_ops);
"""

_ready = False


def connect():
    global _ready
    conn = psycopg.connect(config.DATABASE_URL, autocommit=True)
    if not _ready:
        conn.execute(SCHEMA)
        _ready = True
    return conn


def expire(conn, org_id, project, now):
    """Yesterday's new is today's normal."""
    cur = conn.execute("UPDATE ml_newcheck_templates SET verdict='seen', expires_at=NULL "
                       "WHERE org_id=%s AND project=%s AND verdict='new' AND expires_at < %s",
                       (org_id, project, now))
    return cur.rowcount


def count(conn, org_id, project):
    row = conn.execute("SELECT count(*) FILTER (WHERE verdict='seen'), count(*) FILTER (WHERE verdict='new') "
                       "FROM ml_newcheck_templates WHERE org_id=%s AND project=%s", (org_id, project)).fetchone()
    return {"seen": row[0], "new": row[1]}


def exact(conn, key, template):
    return conn.execute("SELECT verdict FROM ml_newcheck_templates WHERE org_id=%s AND project=%s AND service=%s "
                        "AND level=%s AND template=%s", (*key, template)).fetchone()


def nearest(conn, key, template, only_seen=False, limit=None):
    seen = "AND verdict='seen'" if only_seen else ""
    return conn.execute(f"SELECT template, verdict FROM ml_newcheck_templates WHERE org_id=%s AND project=%s "
                        f"AND service=%s AND level=%s {seen} ORDER BY template <-> %s LIMIT %s",
                        (*key, template, limit or config.NEIGHBOURS)).fetchall()


def save(conn, key, template, verdict, path, score, near, lines, now):
    expires = int(now + config.NEW_TTL_HOURS * 3600) if verdict == "new" else None
    conn.execute(
        "INSERT INTO ml_newcheck_templates (org_id, project, service, level, template, verdict, path, score, "
        "nearest, lines, first_seen, last_seen, expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (org_id, project, service, level, template) DO UPDATE SET "
        "lines = ml_newcheck_templates.lines + excluded.lines, last_seen = excluded.last_seen",
        (*key, template, verdict, path, score, near, lines, now, now, expires))


def touch(conn, key, template, lines, now):
    conn.execute("UPDATE ml_newcheck_templates SET lines = lines + %s, last_seen = %s WHERE org_id=%s AND "
                 "project=%s AND service=%s AND level=%s AND template=%s", (lines, now, *key, template))


def forget(conn, org_id, project):
    return conn.execute("DELETE FROM ml_newcheck_templates WHERE org_id=%s AND project=%s",
                        (org_id, project)).rowcount


def now():
    return int(time.time())
