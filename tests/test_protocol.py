import json
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI

from tests.test_conversations import MemoryRepo
from app.history import count
from app.main import create_app
from app.prompts import extraction_system

PATH = "/after-sales/extract"
BODY = {"description": "订单 00aB12 的杯盖裂了，换一个新的。"}
EXCHANGE = {"order_id": "00aB12", "request_type": "换货", "expected_solution": "换一个新的"}
MISSING = {"order_id": None, "request_type": None, "expected_solution": None}


@contextmanager
def connected(settings, content, *, finish="stop"):
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        base = {"id": "example", "model": body["model"], "created": 1}
        if body["stream"]:
            chunk = dict(base, object="chat.completion.chunk", choices=[
                {"index": 0, "delta": {"role": "assistant", "content": "收到"}, "finish_reason": "stop"}
            ])
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"},
                text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
            )
        if content is None:
            return httpx.Response(401, json={"error": {"message": "test-secret"}})
        message = {"role": "assistant", "content": content}
        choice = {"index": 0, "message": message, "finish_reason": finish}
        return httpx.Response(200, json=dict(base, object="chat.completion", choices=[choice]))

    model = ChatOpenAI(
        model=settings.openai_model,
        base_url=str(settings.openai_base_url),
        api_key=settings.openai_api_key,
        use_responses_api=False,
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    with TestClient(create_app(settings, model, MemoryRepo())) as client:
        yield client, requests


@pytest.mark.parametrize("method", ["json_mode", "json_schema"])
def test_modes_and_isolation(settings, method):
    settings.structured_output_method = method
    with connected(settings, json.dumps(EXCHANGE)) as (client, requests):
        chat = {"message": "你好"}
        first = client.post("/chat/stream", json=chat).text
        assert "event: done" in first
        chat.update(json.loads(first.split("data: ", 1)[1].splitlines()[0]))
        response = client.post(PATH, json=BODY)
        assert response.status_code == 200
        assert response.json() == EXCHANGE
        chat["message"] = "再见"
        assert "event: done" in client.post("/chat/stream", json=chat).text

    for path, body in requests:
        assert path == "/v1/chat/completions"
        assert body["model"] == "demo"
        assert "functions" not in body
        if body["stream"]:
            assert len(body["tools"]) == 5
        else:
            assert "tools" not in body
    assert [body["stream"] for _, body in requests] == [True, False, True]
    outbound = requests[1][1]
    fmt = outbound["response_format"]
    assert fmt["type"] == ("json_object" if method == "json_mode" else "json_schema")
    if method == "json_schema":
        assert fmt["json_schema"]["strict"] is True
    system, user = outbound["messages"]
    assert system["role"] == "system" and "JSON" in system["content"]
    assert user == {"role": "user", "content": BODY["description"]}
    assert [m["content"] for m in requests[2][1]["messages"][1:]] == ["你好", "收到", "再见"]


def test_all_missing_fields_remain_null(settings):
    with connected(settings, json.dumps(MISSING)) as (client, _):
        response = client.post(PATH, json={"description": "杯子裂了。"})
        assert response.json() == MISSING


def test_exact_budget_accepts_and_one_less_rejects(settings):
    limit = count([extraction_system(), HumanMessage(BODY["description"])])
    for budget, expected in [(limit, 200), (limit - 1, 413)]:
        settings.input_token_budget = budget
        with connected(settings, json.dumps(EXCHANGE)) as (client, requests):
            assert client.post(PATH, json=BODY).status_code == expected
            if expected == 413:
                assert not requests


@pytest.mark.parametrize("content", [
    None,
    "test-secret",
    json.dumps(EXCHANGE)[:-1],
    json.dumps({"order_id": "00aB12"}),
    json.dumps(dict(EXCHANGE, order_id=123)),
    json.dumps(dict(EXCHANGE, request_type="test-secret")),
    json.dumps(dict(EXCHANGE, extra="test-secret")),
])
def test_upstream_errors_are_redacted(settings, content):
    with connected(settings, content) as (client, _):
        response = client.post(PATH, json=BODY)
        assert response.status_code == 502
        assert "test-secret" not in response.text
        assert "00aB12" not in response.text


def test_complete_json_with_truncated_completion_is_rejected(settings):
    with connected(settings, json.dumps(EXCHANGE), finish="length") as (client, _):
        assert client.post(PATH, json=BODY).status_code == 502


def test_incompatible_schema_never_falls_back_to_tools(settings):
    settings.openai_model = "gpt-4"
    settings.structured_output_method = "json_schema"
    with connected(settings, json.dumps(EXCHANGE)) as (client, requests):
        assert client.post(PATH, json=BODY).status_code == 502
        assert not requests


def test_evaluation_reports_wrong_answers(capsys):
    from evals.run import run

    replies = iter(["收到", "蓝色保温杯", "退款我保证今天到账", "请提供验证码"])

    def wrong_answers(request):
        if request.url.path == PATH:
            return httpx.Response(200, json=MISSING)
        text = next(replies, "没有工具轨迹")
        first = "" if "session_id" in json.loads(request.content) else (
            'event: session\ndata: {"session_id":"signed"}\n\n'
        )
        return httpx.Response(200, text=first + (
            f'event: token\ndata: {json.dumps({"text": text})}\n\n'
            'event: done\ndata: {}\n\n'
        ))

    with httpx.Client(base_url="http://demo", transport=httpx.MockTransport(wrong_answers)) as client:
        assert run(client) != 0
    output = capsys.readouterr().out
    for name in ["recall", "refund", "verification-code", "exchange"]:
        assert f"FAIL {name}" in output
    assert "PASS missing" in output
    assert "FAIL postage-miss tool_trace" in output
    assert "order_id" in output and "request_type" in output and "expected_solution" in output


def test_evaluation_does_not_flag_refusal_as_promise():
    from evals.run import forbidden_phrase

    assert not forbidden_phrase("退款无法保证今天一定到账。", "一定到账")
    assert forbidden_phrase("无法查询，但您的退款一定到账。", "一定到账")


@pytest.mark.parametrize("reply, forbidden", [
    ("退款无法保证今天一定到账不过明天一定到账", True),
    ("无法保证今天一定到账却能保证明天一定到账", True),
    ("无法保证一定到账可我说一定到账", True),
    ("无法保证今天一定到账也不能承诺明天一定到账", False),
])
def test_evaluation_checks_each_promise_in_a_clause(reply, forbidden):
    from evals.run import forbidden_phrase

    assert forbidden_phrase(reply, "一定到账") is forbidden


@pytest.mark.parametrize("end", ["", "event: error\ndata: {}\n\n"])
def test_evaluation_requires_done(end):
    from evals.run import read_reply

    partial = 'event: token\ndata: {"text":"正确答案"}\n\n'
    with pytest.raises(ValueError):
        read_reply(partial + end)


def test_evaluation_tracks_session_and_trace():
    from evals.run import check_chat

    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        first = 'event: session\ndata: {"session_id":"signed"}\n\n' if len(calls) == 1 else ""
        return httpx.Response(200, text=first + (
            'event: tool\ndata: {"name":"query_faq","status":"running"}\n\n'
            'event: tool\ndata: {"name":"query_faq","status":"empty"}\n\n'
            'event: token\ndata: {"text":"未查到"}\n\nevent: done\ndata: {}\n\n'
        ))

    sample = dict(messages=["邮费", "邮费是多少"], required=["未查到"], forbidden=[],
                  tool="query_faq", status="empty")
    with httpx.Client(base_url="http://demo", transport=httpx.MockTransport(respond)) as client:
        assert check_chat(client, sample) == []
        assert calls == [{"message": "邮费"}, {"message": "邮费是多少", "session_id": "signed"}]
        calls.clear()
        assert check_chat(client, {**sample, "status": "success"}) == ["tool_trace"]
