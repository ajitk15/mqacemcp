"""Opt-in live model check with synthetic data only. Uses the agent's normal configuration."""

import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
logging.disable(logging.CRITICAL)
import app
import agent
from schemas import ChatRequest, ResetRequest
from langchain_core.tools import tool
from langchain.agents import create_agent
from langgraph.checkpoint.memory import InMemorySaver


@tool
def lookup():
    """Return the synthetic reference number."""
    return "73821"


async def run():
    model = agent._build_llm()
    if model.model_name not in {"gpt-6.2-sol", "gpt-6.2-astra"}:
        raise ValueError("Unsupported test configuration")
    print(model.model_name, flush=True)
    memory = InMemorySaver()
    graph = create_agent(
        model=model,
        tools=[lookup],
        checkpointer=memory,
        system_prompt="Use lookup for the first question. Answer only with digits.",
    )
    app._state["checkpointer"] = memory
    for i, message in enumerate(
        [
            "Call lookup now and give its reference number.",
            "Repeat that number from memory without a tool.",
        ]
    ):
        req = ChatRequest(message=message, thread_id="synthetic")
        events = [
            json.loads(chunk.decode()[6:]) async for chunk in app._run(graph, req)
        ]
        kinds = [event["kind"] for event in events]
        if "error" in kinds:
            print(next(e["message"] for e in events if e["kind"] == "error"))
            return 1
        answer = "".join(e["text"] for e in events if e["kind"] == "token")
        print(
            "Turn",
            i + 1,
            "events",
            sorted(set(kinds)),
            "correct",
            answer.strip() == "73821",
            flush=True,
        )
        if answer.strip() != "73821" or ("tool_result" in kinds) != (i == 0):
            return 1
    await app.reset(ResetRequest(thread_id="synthetic"))
    assert not (
        await graph.aget_state({"configurable": {"thread_id": "synthetic"}})
    ).values.get("messages")
    print("Reset passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run()))
    except Exception as exc:
        print(type(exc).__name__)
        sys.exit(1)
