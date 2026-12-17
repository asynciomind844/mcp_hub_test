import json
import logging
import time
from uuid import uuid4

import tiktoken

from app import database as db

encoding = tiktoken.get_encoding("cl100k_base_offline")


def elapsed(start):
    return round((time.perf_counter() - start) * 1000, 2)


def record(
    name,
    arguments,
    result,
    started,
    duration,
    connected,
    received,
    status,
    agent=None,
    session_tag=None,
):
    try:
        usage = (result.meta or {}).get("hub/usage")
        counts = [None, None]
        if isinstance(usage, dict):
            values = [usage.get(key) for key in ("input_tokens", "output_tokens")]
            if all(type(n) is int and 0 <= n < 10**12 for n in values):
                counts = values
        request = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
        response = result.model_dump_json(by_alias=True, exclude_none=True, exclude={"meta"})
        db.insert_call(
            (
                uuid4().hex,
                started,
                name,
                status,
                duration,
                connected,
                received,
                len(encoding.encode_ordinary(request)),
                len(encoding.encode_ordinary(response)),
                *counts,
                agent,
                session_tag,
            )
        )
    except Exception:
        logging.getLogger(__name__).exception("Could not record tool metrics")
