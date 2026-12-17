"""Optional local timing events. Never persist chat, arguments or exception text."""

import os
import re
import sqlite3
import time
from contextlib import closing


def record(question, stage, elapsed=None, outcome="ok", request=None):
    try:
        path = os.getenv("MQ_TRACE_DB")
        if not path or not re.fullmatch("[0-9a-f]{32}", question or ""):
            return
        with closing(sqlite3.connect(path, timeout=0.05)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS events "
                "(ts REAL, question TEXT, stage TEXT, ms INTEGER, outcome TEXT, request TEXT)"
            )
            db.execute(
                "INSERT INTO events VALUES (?,?,?,?,?,?)",
                (time.time(), question, stage, elapsed, outcome, request),
            )
            db.commit()
    except (OSError, sqlite3.Error):
        pass
