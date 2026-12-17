"""Loopback-only companion dashboard. Read original query records without mutating them."""

import os
import sqlite3
import sys
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import parse_qs

import uvicorn
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
from analyze_logs import parse_logs

load_dotenv(ROOT / "dashboard_v2/.env")
DB = Path(os.getenv("MQ_TRACE_DB", ROOT / "logs/events.sqlite"))
LOG = Path(os.getenv("MQ_QUERY_DIR", ROOT / "mqacemcpserver/logs"))


def traces(since):
    if not DB.exists():
        return []
    with closing(sqlite3.connect(DB, timeout=0.2)) as db:
        return db.execute(
            "SELECT * FROM events WHERE ts>=? ORDER BY ts", (since,)
        ).fetchall()


def render(hours):
    since = time.time() - hours * 3600 if hours else 0
    records = [
        r
        for r in parse_logs(LOG, verbose=False)
        if not hours or datetime.fromisoformat(r["ts"]).timestamp() >= since
    ]
    by_id = {r["request_id"]: r for r in records}
    errors = sum(r["outcome"] != "success" for r in records)
    average = (
        round(sum(r["latency_ms"] for r in records) / len(records)) if records else None
    )
    questions = defaultdict(list)
    warning = ""
    try:
        for row in traces(since):
            questions[row[1]].append(row)
    except sqlite3.Error:
        warning = "Question tracking unavailable"
    totals = [
        row for group in questions.values() for row in group if row[2] == "complete"
    ]
    cards = [
        ("Questions finished", len(totals)),
        ("Questions failed", sum(r[4] != "ok" for r in totals)),
        ("Tool calls", len(records)),
        ("Tool errors", errors),
        ("Mean tool time", ms(average)),
    ]
    html = """<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=60>
<title>MQ + ACE | Request timeline</title><style>
body{margin:4% auto;width:92%;max-width:1200px;background:#f1f5f8;color:#143044;font:16px system-ui}
header,section{display:flex;gap:14px;flex-wrap:wrap;align-items:center;justify-content:space-between}
article,table{background:white;border-radius:12px;box-shadow:0 2px 6px #1231}
article{padding:20px;flex:1;min-width:120px}b{display:block;font-size:29px}
a{color:#006b66;margin:6px}table{width:100%;border-collapse:collapse}
td,th{padding:14px;text-align:left;border-bottom:1px solid #dce4eb}
small,th{color:#516572}summary{cursor:pointer;color:#006b66}.error{color:#ae3027}
</style><header><h1>MQ + ACE / Request timeline</h1>
<nav><a href="?h=1">1 hour</a><a href="?h=24">24 hours</a><a href="?h=0">All logs</a></nav></header>"""
    html += f"<p>{'Last ' + str(hours) + ' hours' if hours else 'All retained logs'} · Updated {time.strftime('%H:%M:%S')} · {warning}</p>"
    html += (
        "<section>"
        + "".join(f"<article>{k}<b>{v}</b></article>" for k, v in cards)
        + "</section>"
    )
    html += "<h2>Latest questions</h2><table><tr><th>Local time<th>First text<th>Full answer<th>Result<th>Steps in completion order</tr>"
    for q, rows in list(questions.items())[-100:][::-1]:
        stages = {r[2]: r for r in rows}
        steps = []
        for _, _, stage, duration, status, rid in rows:
            if stage == "tool":
                tool = by_id.get(rid, {})
                stage = tool.get("tool", "Unmatched tool")
                duration = tool.get("latency_ms")
                status = tool.get("outcome", "unavailable")
            steps.append(escape(f"{stage} · {ms(duration)} · {status}"))
        result = stages["complete"][4] if "complete" in stages else "Incomplete"
        first = ms(stages["first text"][3]) if "first text" in stages else "—"
        total = ms(stages["complete"][3]) if "complete" in stages else "—"
        html += (
            f"<tr><td>{datetime.fromtimestamp(rows[0][0]):%d %b %H:%M:%S}<td>{first}<td>{total}"
            f"<td class='{escape(result)}'>{escape(result)}<td><details><summary>{escape(q[:8])}</summary>"
            + "<br>".join(steps)
            + "</details></tr>"
        )
    html += "</table><p>— indicates unavailable timing. Older tool logs have no question timeline.</p>"
    html += "<h2>Latest tool calls</h2><table><tr><th>Time<th>Tool<th>Result<th>Duration</tr>"
    for r in sorted(records, key=lambda x: x["ts"], reverse=True)[:100]:
        html += (
            "<tr>"
            + "".join(
                "<td>" + escape(str(x))
                for x in (r["ts"], r["tool"], r["outcome"], ms(r["latency_ms"]))
            )
            + "</tr>"
        )
    return html + "</table>"


def ms(value):
    return "—" if value is None else f"{value} ms"


async def app(scope, receive, send):
    import asyncio

    if scope["path"] == "/healthz":
        body = "ok"
    else:
        hours = parse_qs(scope["query_string"].decode("ascii", "ignore")).get(
            "h", ["24"]
        )[0]
        body = await asyncio.to_thread(
            render, int(hours) if hours in ("0", "1", "24") else 24
        )
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/html; charset=utf-8"),
                (b"cache-control", b"no-store"),
                (
                    b"content-security-policy",
                    b"default-src 'none'; style-src 'unsafe-inline'",
                ),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body.encode()})


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.getenv("DASHBOARD_V2_PORT", "8005")),
        lifespan="off",
        ws="none",
        ssl_certfile=os.getenv("MCP_TLS_CERT") or None,
        ssl_keyfile=os.getenv("MCP_TLS_KEY") or None,
    )
