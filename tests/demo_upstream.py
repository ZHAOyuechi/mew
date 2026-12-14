"""Local protocol fixture. Replays the labels without calling any model."""

import asyncio
import json

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse

from app.config import Settings
from app.main import create_app
from tests.test_conversations import MemoryRepo
from evals.run import examples

upstream = FastAPI()


def offline():
    settings = Settings(
        _env_file=None,
        openai_base_url="http://127.0.0.1:18001/v1",
        openai_api_key="offline",
        openai_model="demo",
        structured_output_method="json_mode",
        input_token_budget=4096,
        chat_thinking=None,
        session_secret="offline-only-secret-for-local-demo",
    )
    return create_app(settings, repo=MemoryRepo())


def reply(messages):
    question = messages[-1]["content"]
    if "验证码" in question:
        return "请不要提供验证码。"
    if "退款" in question:
        return "退款无法保证今天一定到账。"
    if "刚才" in question and any("A00123" in m["content"] for m in messages[:-1]):
        return "您提到的是蓝色保温杯，订单号 A00123。"
    return "您好，请保留商品照片，联系商家申请售后。"


@upstream.post("/v1/chat/completions")
async def complete(body: dict):
    if body["model"] != "demo" or "functions" in body or ("tools" in body and not body["stream"]):
        raise HTTPException(400)
    messages = body["messages"]
    base = {"id": "demo", "model": "demo", "created": 1}
    if body["stream"]:
        async def stream():
            text = reply(messages)
            for part in [text[:4], text[4:], ""]:
                choice = {"index": 0, "delta": {"content": part}, "finish_reason": None if part else "stop"}
                chunk = dict(base, object="chat.completion.chunk", choices=[choice])
                yield f"data: {json.dumps(chunk)}\n\n"
                await asyncio.sleep(0.1)
            yield "data: [DONE]\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    for sample in examples("after_sales.json"):
        if messages[-1]["content"] == sample["description"]:
            message = {"role": "assistant", "content": json.dumps(sample["expected"])}
            choice = {"index": 0, "message": message, "finish_reason": "stop"}
            return dict(base, object="chat.completion", choices=[choice])
    raise HTTPException(400)
