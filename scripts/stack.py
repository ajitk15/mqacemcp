"""Shared service launcher. Stop requests go to the owning worker, never to a numeric PID."""

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import runpy
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from urllib.request import build_opener, HTTPSHandler, ProxyHandler

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "logs/startup"
STATE = Path(os.getenv("MQ_STACK_STATE", ROOT / "scripts/.services"))
PY = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
SERVICES = {
    "mcp": ("mqacemcpserver", "mqacemcpserver.py", "/healthz"),
    "agent": ("agent", "app.py", "/api/health"),
    "frontend": ("frontend", "app.py", "/_stcore/health"),
    "dashboard": ("dashboard", "dashboard_server.py", "/healthz"),
    "dashboard_v2": ("dashboard", "../dashboard_v2/app.py", "/healthz"),
}


def settings(folder):
    env = {}
    path = ROOT / folder / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, val = line.partition("=")
            if sep and not key.strip().startswith("#"):
                env[key.strip()] = val.split(" #")[0].strip().strip("'\"")
    return env


def config(frontend):
    m = settings("mqacemcpserver")
    base = ROOT / "mqacemcpserver"
    log_dir = (
        base / m["LOG_DIR"]
        if m.get("LOG_DIR")
        else (base if (base / "resources").is_dir() else ROOT) / "logs"
    )
    common = {
        "MQ_QUERY_DIR": str(log_dir),
        "MQ_TRACE_DB": str(ROOT / "logs/events.sqlite"),
    }
    tls = {
        k: str(base / m[k]) if m.get(k) else "" for k in ("MCP_TLS_CERT", "MCP_TLS_KEY")
    }
    ports = dict(
        mcp=m.get("MCP_PORT", 8010),
        frontend=frontend,
        agent=settings("agent").get("CHAT_PORT", 8002),
        dashboard=settings("dashboard").get("MCP_DASHBOARD_PORT", 8004),
        dashboard_v2=settings("dashboard_v2").get("DASHBOARD_V2_PORT", 8005),
    )
    for name in SERVICES:
        port = ports[name]
        env = common.copy()
        if name == "mcp":
            env.update(
                MCP_TRANSPORT=m.get("MCP_TRANSPORT", "streamable-http"),
                MCP_PORT=str(port),
            )
        if name == "agent":
            env["CHAT_PORT"] = str(port)
        if name.startswith("dashboard"):
            env.update(tls)
        if name == "dashboard":
            servers = [
                dict(
                    name=f"mqacemcpserver (:{ports['mcp']})",
                    key="single",
                    log_dir=common["MQ_QUERY_DIR"],
                )
            ]
            env.update(
                MCP_DASHBOARD_PORT=str(port),
                MCP_DASHBOARD_SERVERS_JSON=json.dumps(servers),
                MCP_DASHBOARD_REFRESH_SECONDS="60",
            )
        if name == "dashboard_v2":
            env["DASHBOARD_V2_PORT"] = str(port)
        scheme = (
            "https"
            if name in ("mcp", "dashboard", "dashboard_v2") and all(tls.values())
            else "http"
        )
        yield name, port, env, scheme


class Output:
    encoding = "utf-8"

    def __init__(self, name):
        self.handler = RotatingFileHandler(
            LOG / (name + ".log"), maxBytes=5_000_000, backupCount=3, encoding="utf-8"
        )

    def write(self, line):
        if isinstance(line, bytes):
            line = line.decode("utf8", "replace")
        if line.strip():
            self.handler.handle(
                logging.LogRecord("service", 20, "", 0, line.rstrip(), (), None)
            )
        return len(line)

    @property
    def buffer(self):
        return self

    def flush(self):
        self.handler.flush()

    def isatty(self):
        return False


def worker(name, port):
    import _thread

    sys.stdout = sys.stderr = Output(name)
    folder, entry, _ = SERVICES[name]
    path = (ROOT / folder / entry).resolve()
    sys.path.insert(0, str(path.parent))
    sys.path.append(str(ROOT / "dashboard_v2"))
    if not (ROOT / "dashboard_v2/mq_trace.py").is_file():
        os.environ.pop("MQ_TRACE_DB", None)
    if name in ("agent", "frontend"):
        os.chdir(path.parent)
    control = socket.socket()
    control.bind(("127.0.0.1", 0))
    control.listen()
    token = secrets.token_hex(32)
    info = dict(
        pid=os.getpid(),
        started=time.time(),
        name=name,
        port=port,
        control=control.getsockname()[1],
        token=token,
    )
    state = STATE / (name + ".json")
    with state.open("x", encoding="utf8") as f:
        json.dump(info, f)

    def listen():
        while True:
            conn, _ = control.accept()
            with conn:
                conn.settimeout(1)
                try:
                    with conn.makefile("rb") as stream:
                        message = stream.readline(128).strip()
                    action = message.split(b" ", 1)[0]
                    if action not in (b"stop", b"ping") or not secrets.compare_digest(
                        message, action + b" " + token.encode()
                    ):
                        continue
                    conn.sendall(str(os.getpid()).encode())
                    if action == b"stop":
                        _thread.interrupt_main()
                        time.sleep(8)
                        os._exit(1)  # only this worker, never another process
                except OSError:
                    continue

    threading.Thread(target=listen, daemon=True).start()
    try:
        if name == "frontend":
            sys.argv = [
                "streamlit",
                "run",
                str(path),
                "--server.port",
                str(port),
                "--server.headless",
                "true",
            ]
            runpy.run_module("streamlit", run_name="__main__")
        else:
            sys.argv = [str(path)]
            runpy.run_path(str(path), run_name="__main__")
    finally:
        if state.exists() and read(state) == info:
            state.unlink(missing_ok=True)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def contact(info, action="ping"):
    try:
        with socket.create_connection(("127.0.0.1", info["control"]), timeout=1) as s:
            s.sendall(f"{action} {info['token']}\n".encode())
            return s.recv(32) == str(info["pid"]).encode()
    except OSError:
        return False


def occupied(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def stop(name, path):
    if not path.exists():
        return True, "-", "No managed worker"
    info = read(path)
    port = info["port"]
    if info["name"] != name:
        return False, port, "Identity mismatch"
    sent = contact(info, "stop")
    for _ in range(55 if sent else 1):
        if not occupied(port) and not contact(info):
            path.unlink(missing_ok=True)
            return True, port, "Stopped" if sent else "Already stopped"
        time.sleep(0.2)
    return False, port, "Unverified or port still occupied"


def start(name, path, port, env, scheme):
    folder, _, endpoint = SERVICES[name]
    python = ROOT / folder / PY
    proc = None
    if path.exists():
        info = read(path)
        if info["name"] != name or info["port"] != port:
            return False, "Tracked configuration differs, run stop-all first"
        if not contact(info):
            return False, "Stale tracking record, run stop-all first"
    else:
        if occupied(port):
            return False, "Port already in use"
        flags = (
            {"creationflags": subprocess.CREATE_NO_WINDOW}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        proc = subprocess.Popen(
            [str(python), str(Path(__file__).resolve()), "worker", name, str(port)],
            cwd=ROOT,
            env={**os.environ, **env},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **flags,
        )
    # Only the fixed local readiness probe accepts the development self-signed certificate.
    opener = build_opener(
        ProxyHandler({}), HTTPSHandler(context=ssl._create_unverified_context())
    )
    deadline = time.monotonic() + 45
    reason = "Readiness timeout"
    while time.monotonic() < deadline:
        if proc and proc.poll() is not None:
            return False, "Exited during startup"
        try:
            with opener.open(
                f"{scheme}://127.0.0.1:{port}{endpoint}", timeout=1
            ) as response:
                if name == "agent" and not json.load(response)["mcp_connected"]:
                    reason = "No MCP tools connected"
                elif path.exists() and contact(read(path)):
                    return True, "Ready" if proc else "Already running"
        except (OSError, ValueError):
            pass
        time.sleep(0.25)
    return False, reason


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop"])
    parser.add_argument("--port", type=int, default=8003)
    parser.add_argument("--skip", action="append", default=[])
    args = parser.parse_args()
    LOG.mkdir(exist_ok=True, parents=True)
    STATE.mkdir(exist_ok=True, mode=0o700)
    rows = []
    ok = True
    services = (
        list(config(args.port))
        if args.action == "start"
        else [(name, "-", {}, None) for name in reversed(SERVICES)]
    )
    for name, port, env, scheme in services:
        if name in args.skip:
            continue
        path = STATE / (name + ".json")
        try:
            if args.action == "stop":
                good, port, status = stop(name, path)
            else:
                good, status = start(name, path, int(port), env, scheme)
        except (OSError, ValueError, KeyError, OverflowError) as e:
            good, status = False, str(e)
        ok &= good
        rows.append(f"{name:16} {port!s:6} {'' if good else 'FAILED: '}{status}")
    summary = "\n".join(
        [
            args.action.upper() + (" SUCCESSFUL" if ok else " FAILED"),
            *rows,
            f"Logs: {LOG}",
        ]
    )
    print(summary)
    Output("launcher").write(time.ctime() + "\n" + summary)
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        worker(sys.argv[2], int(sys.argv[3]))
    else:
        sys.exit(main())
