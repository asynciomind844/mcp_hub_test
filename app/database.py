"""SQLite schema, migrations and parameterized queries for MCP Hub."""

import os
import sqlite3
import time
from contextlib import closing

DB = os.getenv("HUB_DB", "hub.sqlite")
IntegrityError = sqlite3.IntegrityError


def sql(statement, args=()):
    with closing(sqlite3.connect(DB)) as db, db:
        return db.execute(statement, args).fetchall()


def setup_auth():
    sql("CREATE TABLE IF NOT EXISTS admin(id INTEGER PRIMARY KEY, salt BLOB, verifier BLOB)")
    sql(
        "CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY, expires INTEGER, verifier BLOB)"
    )
    sql("""CREATE TABLE IF NOT EXISTS api_keys(
        id INTEGER PRIMARY KEY, name TEXT, digest TEXT UNIQUE, suffix TEXT,
        created TEXT DEFAULT CURRENT_TIMESTAMP, revoked TEXT
    )""")
    if "tools" not in {row[1] for row in sql("PRAGMA table_info(api_keys)")}:
        sql("ALTER TABLE api_keys ADD COLUMN tools TEXT")


def initialize(demos):
    setup_auth()
    sql(
        "CREATE TABLE IF NOT EXISTS servers(name TEXT PRIMARY KEY, url TEXT UNIQUE, enabled INTEGER)"
    )
    if "credential" not in {row[1] for row in sql("PRAGMA table_info(servers)")}:
        sql("ALTER TABLE servers ADD COLUMN credential BLOB")
    for name, url in demos.items():
        sql(
            "INSERT OR IGNORE INTO servers(name,url,enabled) VALUES (?, ?, ?)",
            (name, url, name == "catalog"),
        )
    sql("""CREATE TABLE IF NOT EXISTS calls(
        id TEXT PRIMARY KEY, started INTEGER, tool TEXT, status TEXT,
        duration REAL, connected REAL, received REAL,
        request_tokens INTEGER, response_tokens INTEGER,
        model_input INTEGER, model_output INTEGER
    )""")
    if "agent" not in {row[1] for row in sql("PRAGMA table_info(calls)")}:
        sql("ALTER TABLE calls ADD COLUMN agent TEXT")
    if "session_tag" not in {row[1] for row in sql("PRAGMA table_info(calls)")}:
        sql("ALTER TABLE calls ADD COLUMN session_tag TEXT")
    sql("CREATE INDEX IF NOT EXISTS calls_started ON calls(started DESC)")


def replace_admin(salt, verifier):
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("INSERT OR REPLACE INTO admin VALUES (1, ?, ?)", (salt, verifier))
        db.execute("DELETE FROM sessions")


def admin():
    return sql("SELECT salt, verifier FROM admin WHERE id=1")


def session_valid(token_hash):
    return bool(
        sql(
            """SELECT 1 FROM sessions JOIN admin USING(verifier)
                       WHERE digest=? AND expires>?""",
            (token_hash, time.time()),
        )
    )


def create_session(token_hash, expires, verifier):
    sql("DELETE FROM sessions WHERE expires<=?", (time.time(),))
    sql("INSERT INTO sessions VALUES (?,?,?)", (token_hash, expires, verifier))


def delete_session(token_hash):
    sql("DELETE FROM sessions WHERE digest=?", (token_hash,))


def find_key(key_hash):
    return sql(
        "SELECT id, name, tools FROM api_keys WHERE digest=? AND revoked IS NULL", (key_hash,)
    )


def list_keys():
    return sql(
        "SELECT id,name,suffix,created,revoked,json_array_length(tools) FROM api_keys ORDER BY id DESC"
    )


def create_key(name, key_hash, suffix, tools):
    sql(
        "INSERT INTO api_keys(name,digest,suffix,tools) VALUES (?,?,?,?)",
        (name, key_hash, suffix, tools),
    )


def key_access(key_id):
    return sql("SELECT name, tools FROM api_keys WHERE id=? AND revoked IS NULL", (key_id,))


def update_access(key_id, permissions):
    return sql(
        "UPDATE api_keys SET tools=? WHERE id=? AND revoked IS NULL RETURNING id",
        (permissions, key_id),
    )


def revoke(key_id):
    sql("UPDATE api_keys SET revoked=CURRENT_TIMESTAMP WHERE id=? AND revoked IS NULL", (key_id,))


def has_credentials():
    return bool(sql("SELECT 1 FROM servers WHERE credential IS NOT NULL LIMIT 1"))


def list_servers():
    return sql("SELECT name,url,enabled,credential FROM servers ORDER BY name")


def enabled_servers():
    return sql("SELECT name,url,credential FROM servers WHERE enabled")


def server(name, *, enabled_only=False):
    return sql(
        "SELECT url,credential FROM servers WHERE name=? AND (enabled OR ?)",
        (name, not enabled_only),
    )


def update_server(name, url, credential, previous):
    return sql(
        """UPDATE servers SET url=?,credential=?
                  WHERE name=? AND url=? AND credential IS ? RETURNING name""",
        (url, credential, name, *previous),
    )


def add_server(name, url, credential):
    sql(
        "INSERT INTO servers(name,url,enabled,credential) VALUES (?, ?, 1, ?)",
        (name, url, credential),
    )


def set_enabled(name, enabled):
    sql("UPDATE servers SET enabled=? WHERE name=?", (enabled, name))


def insert_call(values):
    sql(
        """INSERT INTO calls(id,started,tool,status,duration,connected,received,
           request_tokens,response_tokens,model_input,model_output,agent,session_tag)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        values,
    )


def recent_calls(limit):
    with closing(sqlite3.connect(DB)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT * FROM calls ORDER BY started DESC, rowid DESC LIMIT ?", (limit + 1,)
        ).fetchall()
        return [dict(row) for row in rows[:limit]], len(rows) > limit
