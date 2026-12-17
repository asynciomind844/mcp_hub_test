import json
import logging
import time
from uuid import uuid4

import tiktoken

encoding = tiktoken.get_encoding("cl100k_base_offline")


def setup(sql):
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


def elapsed(start):
    return round((time.perf_counter() - start) * 1000, 2)


def record(sql, name, arguments, result, started, duration, connected, received, status, agent=None, session_tag=None):
    try:
        usage = (result.meta or {}).get("hub/usage")
        counts = [None, None]
        if isinstance(usage, dict):
            values = [usage.get(key) for key in ("input_tokens", "output_tokens")]
            if all(type(n) is int and 0 <= n < 10**12 for n in values):
                counts = values
        request = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
        response = result.model_dump_json(by_alias=True, exclude_none=True, exclude={"meta"})
        sql("INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            uuid4().hex, started, name, status, duration, connected, received,
            len(encoding.encode_ordinary(request)), len(encoding.encode_ordinary(response)), *counts, agent, session_tag
        ))
    except Exception:
        logging.exception("Could not record tool metrics")
