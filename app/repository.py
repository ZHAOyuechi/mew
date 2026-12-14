import json

from sqlalchemy import URL, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import DatabaseSettings
from app.db import Conversation, Faq, Message, Ticket


class Repository:
    def __init__(self, settings: DatabaseSettings):
        url = URL.create(
            "mysql+aiomysql", username=settings.mysql_user,
            password=settings.mysql_password.get_secret_value(),
            host="127.0.0.1", port=settings.mysql_port, database=settings.mysql_database,
            query={"charset": "utf8mb4"},
        )
        self.engine = create_async_engine(
            url, pool_pre_ping=True, hide_parameters=True, connect_args={"connect_timeout": 4},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def close(self) -> None:
        await self.engine.dispose()

    async def create(self, user_id: str) -> int:
        async with self.sessions.begin() as db:
            row = Conversation(user_id=user_id)
            db.add(row)
            await db.flush()
            return row.id

    async def get(self, cid: int) -> Conversation | None:
        async with self.sessions() as db:
            return await db.get(Conversation, cid)

    async def messages(self, cid: int) -> list[Message]:
        query = select(Message).where(Message.conversation_id == cid).order_by(Message.id)
        async with self.sessions() as db:
            return list(await db.scalars(query))

    async def append(self, cid: int, role: str, content: str | None, *,
                     tool_calls: list[dict] | None = None, tool_call_id: str | None = None) -> None:
        async with self.sessions.begin() as db:
            db.add(Message(conversation_id=cid, role=role, content=content,
                           tool_calls=tool_calls, tool_call_id=tool_call_id))

    async def faq(self, keyword: str) -> list[dict]:
        query = (select(Faq.question, Faq.answer, Faq.category)
                 .where(Faq.question.contains(keyword, autoescape=True))
                 .order_by(Faq.id).limit(3))
        async with self.sessions() as db:
            return [dict(row) for row in (await db.execute(query)).mappings()]

    async def ticket(self, cid: int, call_id: str, number: str, description: str,
                     ticket_type: str, result: str) -> None:
        async with self.sessions.begin() as db:
            # Serialize retries with a possibly still committing first attempt.
            conversation = await db.get(Conversation, cid, with_for_update=True)
            if not conversation or conversation.status == "已结束":
                raise ValueError("inactive conversation")
            existing = await db.get(Ticket, number)
            if existing:
                saved = await db.scalar(select(Message.id).where(
                    Message.conversation_id == cid, Message.role == "tool",
                    Message.tool_call_id == call_id, Message.content == result,
                ))
                if (not saved or existing.conversation_id != cid
                        or existing.description != description or existing.ticket_type != ticket_type):
                    raise ValueError("ticket conflict")
                return
            db.add(Ticket(ticket_no=number, conversation_id=cid, description=description,
                          ticket_type=ticket_type))
            conversation.status = "已转人工"
            db.add(Message(conversation_id=cid, role="tool", content=result, tool_call_id=call_id))

    async def resolve_ticket(self, cid: int, call_id: str, number: str, failure: str) -> str:
        """Serialize the final decision with a commit whose acknowledgement was lost."""
        async with self.sessions.begin() as db:
            if not await db.get(Conversation, cid, with_for_update=True):
                raise ConnectionError("missing conversation")
            ticket = await db.get(Ticket, number)
            if ticket:
                results = await db.scalars(select(Message.content).where(
                    Message.conversation_id == cid, Message.role == "tool",
                    Message.tool_call_id == call_id,
                ))
                for content in results:
                    result = json.loads(content)
                    if (ticket.conversation_id == cid and result.get("status") == "success"
                            and result.get("data", {}).get("ticket_no") == number):
                        return content
                raise ConnectionError("ticket result could not be verified")
            db.add(Message(conversation_id=cid, role="tool", content=failure, tool_call_id=call_id))
            return failure
