"""Integration checks are opt-in and always use the dedicated test container."""
import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DataError, IntegrityError

from app.config import DatabaseSettings
from app.db import Ticket
from app.repository import Repository

pytestmark = pytest.mark.skipif(os.getenv("MEW_TEST_MYSQL") != "1", reason="requires mysql-test")


def mysql_settings():
    return DatabaseSettings(mysql_port=13307, mysql_database="mew_test")


def test_seed_and_like():
    async def check(repo):
        assert "7天" in (await repo.faq("退货政策"))[0]["answer"]
        assert len(await repo.faq("运费")) == 1
        assert not any([await repo.faq(k) for k in ("邮费", "%", "_")])
        async with repo.sessions() as db:
            assert set(await db.scalars(text("SHOW TABLES"))) == {
                "faq", "conversations", "messages", "tickets"
            }
            assert await db.scalar(text("SELECT COUNT(*) FROM faq")) == 2
            assert await db.get(Ticket, "T20260701008")
        with pytest.raises(IntegrityError):
            await repo.append(0, "user", "orphan")

    asyncio.run(with_repo(check))


def test_ticket_replay_and_rollback():
    async def check(repo):
        cid = await repo.create(uuid4().hex)
        number = "T" + uuid4().hex[:24]
        args = (number, "杯子破了", "售后", '{"status":"success"}')
        with pytest.raises(DataError):
            await repo.ticket(cid, "x" * 65, *args)
        assert (await repo.get(cid)).status == "进行中"
        async with repo.sessions() as db:
            assert await db.get(Ticket, number) is None
        call_id = "call-1"
        await repo.ticket(cid, call_id, *args)
        await repo.ticket(cid, call_id, *args)
        assert (await repo.get(cid)).status == "已转人工"
        assert [m.tool_call_id for m in await repo.messages(cid) if m.role == "tool"] == [call_id]
        with pytest.raises(ValueError):
            await repo.ticket(cid, "different", *args)

    asyncio.run(with_repo(check))


async def with_repo(check):
    repo = Repository(mysql_settings())
    try:
        await check(repo)
    finally:
        await repo.close()


def test_http_restart_with_tool(settings, model):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from tests.test_chat import events
    from tests.test_tool_chat import install_calls, request_chunk

    original = model.astream
    install_calls(model, [request_chunk("query_faq", '{"keyword":"退货"}')])
    with TestClient(create_app(settings, model, Repository(mysql_settings()))) as client:
        frames = events(client.post("/chat/stream", json={"message": "退货政策"}).text)
        assert frames[2][1]["status"] == "success" and frames[-1][0] == "done"
        session = frames[0][1]
    model.astream = original
    with TestClient(create_app(settings, model, Repository(mysql_settings()))) as client:
        display = client.post("/chat/history", json=session).json()
        assert display["turns"][0]["tool"]["name"] == "query_faq"
        frames = events(client.post("/chat/stream", json={**session, "message": "继续"}).text)
        assert frames[-1][0] == "done"
        assert [m.type for m in model.calls[-1]] == ["system", "human", "ai", "tool", "ai", "human"]
