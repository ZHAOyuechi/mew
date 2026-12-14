"""One streamed decision, at most one execution, one unbound answer."""
import json
import re
from collections.abc import AsyncIterator

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.conversations import Turn
from app.history import count, prepare
from app.prompts import chat_system
from app.repository import Repository
from app.tools import Toolbox, encode


def decision_budget(repo: Repository, budget: int) -> int:
    # The two requests never contain both the schemas and the current result.
    definitions = [convert_to_openai_tool(t) for t in Toolbox(repo, 0, "").tools]
    overhead = len(json.dumps(definitions, ensure_ascii=False, separators=(",", ":")))
    return budget - max(overhead, 512)


def unique_object(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate argument")
    return obj


def reject_constant(value: str):
    raise ValueError("invalid JSON constant")


def parse_call(chunk: dict) -> tuple[dict, dict]:
    name, call_id, raw = chunk["name"], chunk["id"], chunk["args"]
    if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name or "")
            or not call_id or len(call_id) > 64):
        raise ValueError("invalid tool request")
    # LangChain's partial JSON parser can repair an unfinished stream. Never
    # authorize a business action using the repaired value.
    args = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
    if not isinstance(args, dict):
        raise ValueError("invalid arguments")
    call = {"id": call_id, "type": "function", "function": {"name": name, "arguments": raw}}
    return call, args


async def stream_turn(model, repo: Repository, turn: Turn, question: str,
                      budget: int) -> AsyncIterator[tuple[str, dict]]:
    system, user = chat_system(), HumanMessage(question)
    messages = prepare(system, user, turn.history, decision_budget(repo, budget))
    box = Toolbox(repo, turn.cid, question)
    await repo.append(turn.cid, "user", question)
    parts = []
    calls = None
    reasons = set()
    async for chunk in model.bind_tools(box.tools).astream(messages):
        if reason := chunk.response_metadata.get("finish_reason"):
            reasons.add(reason)
        if chunk.tool_call_chunks:
            calls = chunk if calls is None else calls + chunk
        elif calls is None and chunk.text:
            parts.append(chunk.text)
            yield "token", {"text": chunk.text}

    if calls is not None:
        if reasons != {"tool_calls"}:
            raise ValueError("incomplete request")
        if len(calls.tool_call_chunks) != 1:
            notice = "请一次只问一个问题，这次没有执行任何操作。"
            parts.append(notice)
            yield "token", {"text": notice}
        else:
            call, args = parse_call(calls.tool_call_chunks[0])
            call_id, name = call["id"], call["function"]["name"]
            await repo.append(turn.cid, "assistant", None, tool_calls=[call])
            yield "tool", {"name": name, "status": "running"}
            result = await box.execute(name, args, call_id)
            yield "tool", {"name": name, "status": result["status"]}
            pair = [
                AIMessage(content="", additional_kwargs={"tool_calls": [call]}),
                ToolMessage(content=encode(result), tool_call_id=call_id),
            ]
            followup = prepare(system, user, messages[1:-1], budget - count(pair))
            final_reasons = set()
            parts.clear()
            async for chunk in model.astream([*followup, *pair]):
                if chunk.tool_call_chunks:
                    raise ValueError("unexpected second call")
                if reason := chunk.response_metadata.get("finish_reason"):
                    final_reasons.add(reason)
                if chunk.text:
                    parts.append(chunk.text)
                    yield "token", {"text": chunk.text}
            if final_reasons != {"stop"}:
                raise ValueError("incomplete final answer")
    elif reasons != {"stop"}:
        raise ValueError("incomplete answer")

    answer = "".join(parts)
    if not answer.strip():
        raise ValueError("empty answer")
    await repo.append(turn.cid, "assistant", answer)
    yield "done", {}
