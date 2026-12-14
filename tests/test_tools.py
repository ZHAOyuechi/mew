import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.tools import Toolbox


@pytest.mark.parametrize("name,args", [
    ("unknown", {}),
    ("query_order", {"order_id": 1001}),
    ("query_logistics", {"order_id": "   "}),
    ("query_product", {"product": "杯子", "cid": 1}),
    ("query_faq", {}),
    ("create_ticket", {"description": "破损", "ticket_type": "退款"}),
    ("create_ticket", {"description": "破损", "ticket_type": "售后", "ticket_no": "a"}),
    ("create_ticket", {"type": "tool_call", "id": "nested",
                       "args": {"description": "破损", "ticket_type": "售后"}}),
])
def test_registry_and_strict_args(name, args):
    repo = AsyncMock()
    box = Toolbox(repo, 3, "测试")
    assert {t.name for t in box.tools} == {
        "query_order", "query_logistics", "query_product", "query_faq", "create_ticket"
    }
    result = asyncio.run(box.execute(name, args, "id"))
    assert result["status"] == "error"
    repo.append.assert_awaited_once()
    repo.faq.assert_not_awaited()
    repo.ticket.assert_not_awaited()


@pytest.mark.parametrize("name,args", [
    ("query_order", {"order_id": "001"}),
    ("query_product", {"product": "茶杯"}),
    ("query_logistics", {"order_id": "001"}),
])
def test_demo_stability(name, args):
    repo = AsyncMock()
    a, b = [asyncio.run(Toolbox(repo, 3, "查下").execute(name, args, i)) for i in ("a", "b")]
    assert a == b and a["data"]["demo"] is True
    assert a["status"] == "success"
    assert args.items() <= a["data"].items()


@pytest.mark.parametrize("proposed,actual", [("邮费", "邮费"), ("运费", "邮费是多少")])
def test_original_keyword(proposed, actual):
    repo = AsyncMock()
    repo.faq.return_value = []
    box = Toolbox(repo, 3, "邮费是多少")
    result = asyncio.run(box.execute("query_faq", {"keyword": proposed}, "id"))
    repo.faq.assert_awaited_once_with(actual)
    assert result["status"] == "empty" and result["data"]["matches"] == []
    assert result["data"]["keyword"] == actual


def test_retry_same_ticket():
    repo = AsyncMock()
    attempts, saved_results = [], {}

    async def commit(cid, call_id, number, description, ticket_type, result):
        attempts.append(number)
        saved_results.setdefault(number, result)
        if len(attempts) == 1:
            raise TimeoutError

    repo.ticket.side_effect = commit
    box = Toolbox(repo, 3, "破损，请创建工单")
    args = {"description": "破损", "ticket_type": "售后"}
    result = asyncio.run(box.execute("create_ticket", args, "id"))
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert len(saved_results) == 1
    assert json.loads(saved_results[result["data"]["ticket_no"]]) == result
    repo.append.assert_not_awaited()


@pytest.mark.parametrize("error,attempts", [(ValueError("private"), 1), (ConnectionError(), 2)])
def test_safe_errors(error, attempts):
    repo = AsyncMock()
    repo.faq.side_effect = error
    result = asyncio.run(Toolbox(repo, 1, "运费").execute("query_faq", {"keyword": "运费"}, "id"))
    assert repo.faq.await_count == attempts
    assert result["status"] == "error" and "private" not in str(result)
    repo.append.assert_awaited_once()


def test_timeout_and_cancellation(monkeypatch):
    async def stall(keyword):
        await asyncio.sleep(30)

    repo = AsyncMock()
    repo.faq.side_effect = stall
    box = Toolbox(repo, 1, "运费")
    assert box.timeout == 5
    monkeypatch.setattr(box, "timeout", 0.02)
    result = asyncio.run(box.execute("query_faq", {"keyword": "运费"}, "id"))
    assert result["status"] == "error" and repo.faq.await_count == 2
    repo.faq.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(box.execute("query_faq", {"keyword": "运费"}, "id"))
    assert repo.faq.await_count == 3
    repo.append.assert_awaited_once()
