"""Run with the combined isolated agent and MCP test dependencies."""

from pathlib import Path
import sys
import json

import pytest
import stack

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / d) for d in ("agent", "dashboard_v2", "frontend")]
import agent
import mcp_client
import mq_trace
import client
from dashboard_v2 import app as view


@pytest.mark.parametrize("name", ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-5.4"])
def test_model(monkeypatch, name):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    monkeypatch.setenv("OPENAI_MODEL", name)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    model = agent._build_llm()
    payload = model._get_request_payload(
        "test",
        tools=[
            dict(
                type="function",
                function=dict(
                    name="lookup", parameters=dict(type="object", properties={})
                ),
            )
        ],
    )
    if name.startswith("gpt-6"):
        assert "temperature" not in payload and "input" in payload
        assert payload["store"] is False and payload["tools"][0]["name"] == "lookup"
    else:
        from langchain_openai import ChatOpenAI

        original = ChatOpenAI(model=name, temperature=0, streaming=True)
        assert model._get_request_payload("test") == original._get_request_payload(
            "test"
        )


@pytest.mark.parametrize("transport", ["streamable-http", "sse"])
def test_transport(transport):
    c = mcp_client.build_client(
        "http://localhost/mcp", "test", "test", transport=transport
    )
    server = next(iter(c.connections.values()))
    assert server["transport"] == transport.replace("-", "_")
    assert server["headers"]["Authorization"].startswith("Basic ")


def test_trace(monkeypatch, tmp_path):
    db = tmp_path / "events.db"
    monkeypatch.setenv("MQ_TRACE_DB", str(db))
    monkeypatch.setattr(view, "DB", db)
    monkeypatch.setattr(view, "LOG", tmp_path)

    def fake(message, thread_id, q):
        mq_trace.record(q, "model", 5)
        mq_trace.record(q, "tool", request="id")
        yield {"kind": "token", "text": "secret text"}
        yield {"kind": "done"}

    monkeypatch.setattr(client, "_events", fake)
    list(client.stream_chat("secret question", "thread"))
    log = tmp_path / "queries-test.jsonl"
    row = dict(
        ts="2026-01-01T01:00:00",
        request_id="id",
        tool="lookup",
        outcome="success",
        latency_ms=47,
    )
    log.write_text(json.dumps(row))
    page = view.render(0)
    assert "lookup" in page and "47 ms" in page and "first text" in page
    assert b"secret" not in db.read_bytes()
    assert json.loads(log.read_text()) == row
    monkeypatch.setenv("MQ_TRACE_DB", str(tmp_path))
    assert list(client.stream_chat("still works", "thread"))[-1]["kind"] == "done"


def test_stale(tmp_path, monkeypatch):
    path = tmp_path / "agent.json"
    path.write_text(json.dumps(dict(name="agent", port=8002, pid=1)))
    monkeypatch.setattr(stack, "contact", lambda *a: False)
    monkeypatch.setattr(stack, "occupied", lambda *a: True)
    assert not stack.stop("agent", path)[0] and path.exists()
    monkeypatch.setattr(stack, "occupied", lambda *a: False)
    assert stack.stop("agent", path)[0]
    assert stack.stop("agent", path)[0]


def test_conversation(monkeypatch, tmp_path):
    import asyncio
    import app
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from schemas import ChatRequest, ResetRequest

    monkeypatch.setenv("MQ_TRACE_DB", str(tmp_path / "test.db"))
    monkeypatch.setattr(
        agent, "_build_llm", lambda: FakeListChatModel(responses=["first", "next"])
    )
    graph, memory = agent.build_agent([])
    monkeypatch.setitem(app._state, "checkpointer", memory)

    async def run():
        cfg = {"configurable": {"thread_id": "sample"}}
        for word in ["first", "next"]:
            req = ChatRequest(message="hello", thread_id="sample", question_id="b" * 32)
            chunks = [
                json.loads(chunk.decode()[6:]) async for chunk in app._run(graph, req)
            ]
            assert "".join(c["text"] for c in chunks if c["kind"] == "token") == word
            assert chunks[-1]["kind"] == "done"
            assert mcp_client.question_id.get() is None
        assert len((await graph.aget_state(cfg)).values["messages"]) == 4
        await app.reset(ResetRequest(thread_id="sample"))
        assert not (await graph.aget_state(cfg)).values.get("messages")

    asyncio.run(run())
    monkeypatch.setattr(view, "DB", tmp_path / "test.db")
    assert len([r for r in view.traces(0) if r[2] == "model"]) == 2


def test_tool_roundtrip(monkeypatch):
    import app
    import asyncio
    from schemas import ChatRequest
    from langchain_core.language_models.fake_chat_models import (
        FakeMessagesListChatModel,
    )
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool

    @tool
    def lookup(name: str) -> str:
        """Look up a synthetic queue."""
        return "sample-" + name

    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    fake = Model(
        responses=[
            AIMessage(
                content="",
                tool_calls=[dict(name="lookup", args={"name": "A"}, id="c1")],
            ),
            AIMessage(content="ok"),
        ]
    )
    monkeypatch.setattr(agent, "_build_llm", lambda: fake)
    graph, _ = agent.build_agent([lookup])

    async def run():
        req = ChatRequest(message="test", thread_id="test")
        chunks = [
            json.loads(chunk.decode()[6:]) async for chunk in app._run(graph, req)
        ]
        assert [c["kind"] for c in chunks if c["kind"] != "token"] == [
            "tool_call",
            "tool_result",
            "final",
            "done",
        ]
        assert "sample-A" in json.dumps(chunks)

    asyncio.run(run())
