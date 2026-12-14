import asyncio
import json

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from app.conversations import ClosedSession, Conversations, InvalidSession, SessionBusy
from app.db import Conversation, Message
from app.history import count, prepare


class MemoryRepo:
    def __init__(self):
        self.rows = {}
        self.logs = {}

    async def create(self, user_id):
        cid = len(self.rows) + 1
        self.rows[cid] = Conversation(id=cid, status="进行中", user_id=user_id)
        self.logs[cid] = []
        return cid

    async def get(self, cid):
        return self.rows.get(cid)

    async def messages(self, cid):
        return list(self.logs[cid])

    async def close(self):
        pass

    async def append(self, cid, role, content, **fields):
        self.logs[cid].append(Message(conversation_id=cid, role=role, content=content, **fields))


def test_resume_after_restart_and_trim_whole_call():
    async def exercise():
        repo = MemoryRepo()
        secret = "x" * 32
        async with Conversations(repo, secret).open(None, None) as original:
            cid = original.cid
            for call_id in ["bad", "ok"]:
                await repo.append(cid, "user", "退货？")
                calls = [{"type": "function", "id": call_id, "function": {
                    "name": "query_faq", "arguments": '{"keyword":"退货"}'}}]
                await repo.append(cid, "assistant", None, tool_calls=calls)
                await repo.append(cid, "tool", '{"status":"success","data":"private"}', tool_call_id="ok")
                await repo.append(cid, "assistant", "7天")
            await repo.append(cid, "user", "中断")
        service = Conversations(repo, secret)
        async with service.open(original.session_id, None) as recovered:
            assert recovered.cid == original.cid
            assert [m.type for m in recovered.history] == ["human", "ai", "tool", "ai"]
            assert recovered.history[1].tool_calls[0]["id"] == "ok"
            system, user = SystemMessage("客服"), HumanMessage("继续")
            limit = count([system, *recovered.history, user])
            assert prepare(system, user, recovered.history, limit - 1) == [system, user]
            assert prepare(system, user, recovered.history, limit)[1:-1] == recovered.history
        display = await service.history(original.session_id)
        assert display == {"closed": False, "turns": [{"question": "退货？", "answer": "7天",
                           "tool": {"name": "query_faq", "status": "success"}}]}
        assert "tool_call_id" not in json.dumps(display)

    asyncio.run(exercise())


def test_ownership_and_closed_session():
    async def exercise():
        repo = MemoryRepo()
        conversations = Conversations(repo, "a" * 32)
        async with conversations.open(None, None) as turn:
            sid = turn.session_id
            async with conversations.open(None, turn.visitor) as second:
                assert second.cid != turn.cid
                assert repo.rows[turn.cid].user_id == repo.rows[second.cid].user_id
            with pytest.raises(SessionBusy):
                async with conversations.open(sid, None):
                    pytest.fail()
        with pytest.raises(asyncio.CancelledError):
            async with conversations.open(sid, None):
                raise asyncio.CancelledError
        for tampered in ("foo", "", sid + "1", "非签名", sid[:-1] + ("a" if sid[-1] != "a" else "b")):
            with pytest.raises(InvalidSession):
                await conversations.history(tampered)
        with pytest.raises(InvalidSession):
            await Conversations(repo, "b" * 32).history(sid)
        repo.rows[turn.cid].status = "已结束"
        assert (await conversations.history(sid))["closed"]
        with pytest.raises(ClosedSession):
            async with conversations.open(sid, None):
                pytest.fail()
        repo.rows[turn.cid].user_id = "someone-else"
        with pytest.raises(InvalidSession):
            await conversations.history(sid)
        del repo.rows[turn.cid]
        with pytest.raises(InvalidSession):
            await conversations.history(sid)

    asyncio.run(exercise())
