import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk
from langchain_openai import ChatOpenAI

from app.main import create_app
from tests.test_chat import events


def test_single_call_stream(settings, repo):
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            chunks = [
                {"tool_calls": [{"index": 0, "id": "abc", "type": "function",
                                 "function": {"name": "query_logistics", "arguments": '{"order_'}}]},
                {"tool_calls": [{"index": 0, "function": {"arguments": 'id":"1001"}'}}]},
            ]
            finish = "tool_calls"
        else:
            chunks = [{"content": "物流"}, {"content": "运输中"}]
            finish = "stop"
        output = ""
        for delta in [*chunks, {}]:
            choice = {"index": 0, "delta": delta, "finish_reason": None if delta else finish}
            chunk = dict(id="chat", object="chat.completion.chunk", created=1, model="demo", choices=[choice])
            output += f"data: {json.dumps(chunk)}\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              text=output + "data: [DONE]\n\n")

    model = ChatOpenAI(model="demo", api_key="test", base_url="http://offline/v1",
                       http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
                       use_responses_api=False)
    with TestClient(create_app(settings, model, repo)) as client:
        r = client.post("/chat/stream", json={"message": "查物流 1001"})
        frames = events(r.text)
        assert [k for k, _ in frames] == ["session", "tool", "tool", "token", "token", "done"]
        assert [d["status"] for k, d in frames if k == "tool"] == ["running", "success"]
        assert "order_id" not in r.text and "abc" not in r.text.split("event: tool", 1)[1]
        assert len(requests) == 2 and len(requests[0]["tools"]) == 5 and "tools" not in requests[1]
        rows = repo.logs[1]
        assert [m.role for m in rows] == ["user", "assistant", "tool", "assistant"]
        assert rows[1].tool_calls[0]["id"] == rows[2].tool_call_id == "abc"
        assert requests[1]["messages"][-1]["content"] == rows[2].content
        assert json.loads(rows[2].content)["data"]["order_id"] == "1001"
        display = client.post("/chat/history", json=frames[0][1]).json()
        assert display["turns"][0]["tool"] == {"name": "query_logistics", "status": "success"}
        assert "order_id" not in str(display)


def request_chunk(name, raw, index=0):
    return dict(name=name, args=raw, index=index, id=f"call{index}")


def install_calls(model, calls, again=False):
    async def stream(messages):
        model.calls.append(messages)
        if len(model.calls) == 1 or again:
            yield AIMessageChunk(content="", tool_call_chunks=calls)
            yield AIMessageChunk(content="", response_metadata={"finish_reason": "tool_calls"})
        else:
            yield AIMessageChunk(content="没有查到。", response_metadata={"finish_reason": "stop"})
    model.astream = stream


@pytest.mark.parametrize("raw,multiple", [
    ('{"description":"破损","ticket_type":"售后"', False),
    ('{"description":"破损","description":"重复","ticket_type":"售后"}', False),
    ('{"description":NaN,"description":"破损","ticket_type":"售后"}', False),
    ('{"description":"破损","ticket_type":"售后"}', True),
])
def test_multi_and_invalid(client, model, repo, raw, multiple):
    repo.ticket = AsyncMock()
    calls = [request_chunk("create_ticket", raw)]
    if multiple:
        calls.append(request_chunk("create_ticket", raw, 1))
    install_calls(model, calls)
    r = client.post("/chat/stream", json={"message": "请建单"})
    repo.ticket.assert_not_awaited()
    assert len(model.calls) == 1 and "description" not in r.text
    assert ("一次" in r.text if multiple else "event: error" in r.text)


@pytest.mark.parametrize("again", [False, True])
def test_error_fed_back_once(client, repo, model, again):
    repo.faq = AsyncMock(side_effect=ValueError("private"))
    install_calls(model, [request_chunk("query_faq", '{"keyword":"邮费"}')], again)
    r = client.post("/chat/stream", json={"message": "邮费是多少"})
    assert "private" not in r.text
    assert len(model.calls) == 2
    assert json.loads(model.calls[1][-1].content)["status"] == "error"
    repo.faq.assert_awaited_once()
    assert events(r.text)[-1][0] == ("error" if again else "done")
    assert len(repo.logs[1]) == (3 if again else 4)


def test_http_guards(client, model, repo):
    assert client.post("/chat/stream", json={"message": "a", "session_id": "bad"}).status_code == 403
    assert client.post("/chat/history", json={"session_id": "bad"}).status_code == 403
    assert not repo.logs
    sid = events(client.post("/chat/stream", json={"message": "hi"}).text)[0][1]
    repo.rows[1].status = "已结束"
    assert client.post("/chat/stream", json={**sid, "message": "hi"}).status_code == 409
    assert client.post("/chat/history", json=sid).json()["closed"]
    repo.create = AsyncMock(side_effect=ConnectionError("secret"))
    response = client.post("/chat/stream", json={"message": "hi"})
    assert response.status_code == 503 and "secret" not in response.text


def test_final_save_precedes_done(client, repo):
    repo.append = AsyncMock(side_effect=[None, ConnectionError("secret")])
    response = client.post("/chat/stream", json={"message": "hi"})
    assert events(response.text)[-1][0] == "error"
    assert "event: done" not in response.text and "secret" not in response.text


def test_schema_budget_and_missing_secret(settings, model, repo):
    settings.input_token_budget = 600
    with TestClient(create_app(settings, model, repo)) as client:
        assert client.post("/chat/stream", json={"message": "你好"}).status_code == 413
        assert not repo.rows and not model.calls
    settings.session_secret = None
    with pytest.raises(ValueError, match="SESSION_SECRET"):
        create_app(settings, model, repo)


def test_preamble_is_not_a_final_answer(client, model, repo):
    async def stream(messages):
        if messages[-1].type == "human":
            yield AIMessageChunk(content="请稍候")
            call = request_chunk("query_order", '{"order_id":"1001"}')
            yield AIMessageChunk(content="", tool_call_chunks=[call],
                                 response_metadata={"finish_reason": "tool_calls"})
        else:
            yield AIMessageChunk(content=" ", response_metadata={"finish_reason": "stop"})

    model.astream = stream
    r = client.post("/chat/stream", json={"message": "查订单 1001"})
    assert events(r.text)[-1][0] == "error"
    assert [row.role for row in repo.logs[1]] == ["user", "assistant", "tool"]
