import hmac
import json
import re
import secrets
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from app.db import Conversation, Message
from app.history import SessionBusy
from app.repository import Repository


class InvalidSession(Exception):
    pass


class ClosedSession(Exception):
    pass


@dataclass
class Turn:
    cid: int
    session_id: str
    visitor: str
    history: list[BaseMessage]


def complete_turns(rows: list[Message]) -> Iterator[list[Message]]:
    start = None
    for i in range(len(rows) + 1):
        if i < len(rows) and rows[i].role != "user":
            continue
        if start is not None:
            group = rows[start:i]
            end = group[-1]
            if end.role == "assistant" and end.content and not end.tool_calls:
                if len(group) == 2:
                    yield group
                elif len(group) == 4:
                    request, result = group[1:3]
                    calls = request.tool_calls or []
                    if (request.role == "assistant" and len(calls) == 1
                            and result.role == "tool" and result.content and result.tool_call_id
                            and calls[0]["id"] == result.tool_call_id):
                        yield group
        start = i


def replay(group: list[Message]) -> Iterator[BaseMessage]:
    yield HumanMessage(content=group[0].content)
    if len(group) == 4:
        request, result = group[1:3]
        yield AIMessage(content="", additional_kwargs={"tool_calls": request.tool_calls})
        yield ToolMessage(content=result.content, tool_call_id=result.tool_call_id)
    yield AIMessage(content=group[-1].content)


def display(group: list[Message]) -> dict:
    trace = None
    if len(group) == 4:
        name = group[1].tool_calls[0]["function"]["name"]
        trace = {"name": name, "status": json.loads(group[2].content)["status"]}
    return {"question": group[0].content, "answer": group[-1].content, "tool": trace}


class Conversations:
    def __init__(self, repo: Repository, secret: str):
        self.repo = repo
        self._key = secret.encode()
        self._busy: set[int] = set()

    def _sign(self, payload: str) -> str:
        mac = hmac.digest(self._key, payload.encode(), "sha256").hex()
        return f"{payload}.{mac}"

    def _visitor(self, cookie: str | None) -> str:
        if cookie and re.fullmatch(r"[0-9a-f]{32}\.[0-9a-f]{64}", cookie):
            uid = cookie.split(".")[0]
            if hmac.compare_digest(cookie, self._sign(uid)):
                return uid
        return secrets.token_hex(16)

    async def _resolve(self, token: str) -> Conversation:
        match = re.fullmatch(r"v1\.([1-9][0-9]{0,19})\.([0-9a-f]{32})\.[0-9a-f]{64}", token)
        if not match or not hmac.compare_digest(token, self._sign(token.rsplit(".", 1)[0])):
            raise InvalidSession
        cid, uid = match.groups()
        record = await self.repo.get(int(cid))
        if not record or record.user_id != uid:
            raise InvalidSession
        return record

    async def history(self, session_id: str) -> dict:
        record = await self._resolve(session_id)
        rows = await self.repo.messages(record.id)
        return {"turns": [display(group) for group in complete_turns(rows)],
                "closed": record.status == "已结束"}

    @asynccontextmanager
    async def open(self, session_id: str | None, visitor: str | None) -> AsyncIterator[Turn]:
        if session_id is None:
            uid = self._visitor(visitor)
            cid = await self.repo.create(uid)
            session_id = self._sign(f"v1.{cid}.{uid}")
        else:
            record = await self._resolve(session_id)
            if record.status == "已结束":
                raise ClosedSession
            cid, uid = record.id, record.user_id
        # Single event loop: no await between check and reserve.
        if cid in self._busy:
            raise SessionBusy
        self._busy.add(cid)
        try:
            rows = await self.repo.messages(cid)
            history = [msg for group in complete_turns(rows) for msg in replay(group)]
            yield Turn(cid, session_id, self._sign(uid), history)
        finally:
            self._busy.remove(cid)
