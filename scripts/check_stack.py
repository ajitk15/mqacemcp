"""Opt-in local integration check using separate ports, state and data."""

import os
from pathlib import Path
import tempfile
import stack
import urllib.request


def check():
    with tempfile.TemporaryDirectory() as tmp:
        # Run from a dedicated worker state directory.
        os.environ["MQ_STACK_STATE"] = tmp
        stack.STATE = Path(tmp)
        services = list(stack.config(18003))
        transport = os.getenv("CHECK_TRANSPORT", "streamable-http")
        endpoint = "sse" if transport == "sse" else "mcp"
        ports = dict(
            mcp=18010, agent=18002, frontend=18003, dashboard=18004, dashboard_v2=18005
        )
        try:
            for name, _, env, scheme in services:
                port = ports[name]
                env.update(
                    MCP_SERVERS_JSON="[]",
                    MCP_TRANSPORT=transport,
                    MCP_PORT="18010",
                    CHAT_PORT="18002",
                    MCP_DASHBOARD_PORT="18004",
                    DASHBOARD_V2_PORT="18005",
                    MCP_SSE_URL=f"{services[0][3]}://localhost:18010/{endpoint}",
                    MCP_BACKEND_URL="http://localhost:18002",
                    MQ_TRACE_DB=tmp + "/events.sqlite",
                    LOG_DIR=tmp,
                    MQ_QUERY_DIR=tmp,
                    MCP_DASHBOARD_SERVERS_JSON=stack.json.dumps(
                        [dict(name="test", key="single", log_dir=tmp)]
                    ),
                )
                path = stack.STATE / (name + ".json")
                ok, status = stack.start(name, path, port, env, scheme)
                print(name, status, flush=True)
                assert ok
                assert stack.start(name, path, port, env, scheme) == (
                    True,
                    "Already running",
                )
                if name == "agent":
                    # Exercise a read-only lookup with no real identifier or LLM request.
                    stack.subprocess.run(
                        [
                            str(stack.ROOT / "agent" / stack.PY),
                            "-c",
                            "import asyncio,mcp_client; from dotenv import load_dotenv; load_dotenv('.env'); "
                            "tools=asyncio.run(mcp_client.load_tools()); "
                            "mcp_client.question_id.set('a'*32); "
                            "asyncio.run(next(t for t in tools if t.name=='get_cert_details').ainvoke("
                            "{'search_strings':['synthetic-validation-00000000']}))",
                        ],
                        cwd=stack.ROOT / "agent",
                        env={**os.environ, **env},
                        check=True,
                        timeout=45,
                    )
                if name.startswith("dashboard"):
                    url = f"{scheme}://127.0.0.1:{port}/dashboard"
                    with urllib.request.urlopen(
                        url, context=stack.ssl._create_unverified_context(), timeout=5
                    ) as r:
                        body = r.read()
                        assert len(body) > 100
                        if name == "dashboard_v2":
                            assert (
                                b"aaaaaaaa" in body
                                and b"get_cert_details" in body
                                and b"Unmatched tool" not in body
                            )
            assert (
                stack.start(
                    "dashboard_v2", stack.STATE / "other.json", 18004, env, scheme
                )[0]
                is False
            )
        finally:
            for name in reversed(ports):
                path = stack.STATE / (name + ".json")
                print(name, stack.stop(name, path), flush=True)
                assert stack.stop(name, path)[0]


if __name__ == "__main__":
    check()
