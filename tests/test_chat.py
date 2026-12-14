import asyncio
import json

import pytest
from langchain_core.messages import AIMessageChunk


def events(text):
    result = []
    for frame in text.replace("\r\n", "\n").strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in frame.split("\n"))
        result.append((fields["event"], json.loads(fields["data"])))
    return result


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"session_id": "a"},
        {"session_id": "a", "message": "\n \t"},
        {"session_id": "a", "message": "你好", "extra": True},
        {"session_id": "", "message": "你好"},
        {"session_id": "a" * 256, "message": "你好"},
    ],
)
def test_invalid_chat(client, model, body):
    assert client.post("/chat/stream", json=body).status_code == 422
    assert not model.calls


def test_over_budget_before_stream(client, model):
    body = {"session_id": "a", "message": "问" * 4096}
    r = client.post("/chat/stream", json=body)
    assert r.status_code == 413
    assert not model.calls


def test_invalid_request_does_not_echo_input(client):
    r = client.post("/chat/stream", json={"session_id": "x", "message": ["private"]})
    assert r.status_code == 422
    assert "private" not in r.text


def test_two_turns(client, model):
    body = {}
    for message in ("蓝色保温杯 A00123", "订单号是多少？"):
        body["message"] = message
        r = client.post("/chat/stream", json=body)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert "收到。".encode("utf-8") in r.content
        frames = events(r.text)
        if "session_id" not in body:
            event, session = frames.pop(0)
            assert event == "session" and session["session_id"]
            assert "httponly" in r.headers["set-cookie"].lower()
            body.update(session)
        assert frames == [
            ("token", {"text": "好的"}),
            ("token", {"text": " "}),
            ("token", {"text": "收到。\n"}),
            ("done", {}),
        ]
    messages = model.calls[-1]
    assert [m.type for m in messages] == ["system", "human", "ai", "human"]
    assert [m.content for m in messages[1:]] == [
        "蓝色保温杯 A00123",
        "好的 收到。\n",
        "订单号是多少？",
    ]


async def send_chat(app, session_id, sent, disconnect):
    # Drive ASGI directly to observe frames and signal a mid-stream disconnect.
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/chat/stream",
        "headers": [(b"content-type", b"application/json")],
        "query_string": b"",
    }
    body = json.dumps({"session_id": session_id, "message": "你好"}).encode()
    requests = [{"type": "http.request", "body": body}]

    async def receive():
        if requests:
            return requests.pop()
        await disconnect.wait()
        return {"type": "http.disconnect"}

    await app(scope, receive, sent.put)


@pytest.mark.parametrize("cancel", [False, True])
def test_first_segment_before_completion(app, client, model, cancel):
    async def exercise():
        sent = asyncio.Queue()
        disconnect = asyncio.Event()
        release = asyncio.Event()
        closed = asyncio.Event()

        async def gated(messages):
            try:
                yield AIMessageChunk(content="首段")
                await release.wait()
                yield AIMessageChunk(
                    content="尾段", response_metadata={"finish_reason": "stop"}
                )
            finally:
                closed.set()

        original = model.astream
        model.astream = gated
        task = asyncio.create_task(send_chat(app, None, sent, disconnect))
        assert (await sent.get())["status"] == 200
        session = events((await sent.get())["body"].decode())[0][1]
        first = (await sent.get())["body"].decode()
        assert events(first) == [("token", {"text": "首段"})]
        if cancel:
            disconnect.set()
        else:
            release.set()
        await task
        assert closed.is_set()
        model.astream = original
        return session

    session = asyncio.run(asyncio.wait_for(exercise(), timeout=5))
    r = client.post("/chat/stream", json={**session, "message": "再问"})
    assert r.status_code == 200
    expected = [] if cancel else ["你好", "首段尾段"]
    assert [m.content for m in model.calls[-1][1:-1]] == expected


def test_busy_sessions_rejected_before_stream(app, model):
    async def blocked(messages):
        yield AIMessageChunk(content="首段")
        await asyncio.Event().wait()

    async def exercise():
        sent = asyncio.Queue()
        disconnect = asyncio.Event()
        model.astream = blocked
        task = asyncio.create_task(send_chat(app, None, sent, disconnect))
        try:
            assert (await sent.get())["status"] == 200
            sid = events((await sent.get())["body"].decode())[0][1]["session_id"]
            assert (await sent.get())["body"]
            await send_chat(app, sid, sent, disconnect)
            assert (await sent.get())["status"] == 409
        finally:
            disconnect.set()
            await task

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


@pytest.mark.parametrize(
    "chunks, reason",
    [
        ([], "stop"),
        ([" \n"], "stop"),
        (["部分"], "length"),
        (["部分"], "content_filter"),
        (["部分"], None),
        (["部分", RuntimeError("test-secret raw-error private")], None),
        ([[{"type": "reasoning", "reasoning": "private"}]], "stop"),
    ],
)
def test_failed_turn_is_redacted_and_not_saved(client, model, chunks, reason):
    model.chunks = chunks
    model.finish_reason = reason
    body = {"message": "private"}
    r = client.post("/chat/stream", json=body)
    assert r.status_code == 200
    assert events(r.text)[-1] == ("error", {"code": "upstream_error"})
    assert r.text.count("event: error") == 1
    assert "event: done" not in r.text
    for sensitive in ("test-secret", "raw-error", "private"):
        assert sensitive not in r.text

    model.chunks = ["OK"]
    model.finish_reason = "stop"
    body.update(events(r.text)[0][1])
    retry = client.post("/chat/stream", json=body)
    assert events(retry.text)[-1] == ("done", {})
    assert [m.type for m in model.calls[-1]] == ["system", "human"]
