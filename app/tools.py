import asyncio
import json
import random
import secrets
from typing import Annotated, Literal

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, StringConstraints, ValidationError
from sqlalchemy.exc import DBAPIError

from app.repository import Repository


Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=96)]


class StrictInput(BaseModel, extra="forbid", strict=True):
    pass


class OrderInput(StrictInput):
    order_id: Identifier


class ProductInput(StrictInput):
    product: Identifier


class FaqInput(StrictInput):
    keyword: Identifier


class TicketInput(StrictInput):
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
    ticket_type: Literal["售后", "投诉", "咨询"]


def encode(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def failure(code: str) -> dict:
    return {"status": "error", "code": code}


def transient(exc: Exception) -> bool:
    if isinstance(exc, DBAPIError):
        return exc.connection_invalidated or exc.orig.args[:1] in ((1205,), (1213,), (2006,), (2013,))
    return isinstance(exc, (ConnectionError, TimeoutError))


class Toolbox:
    """One instance per turn. Only the business arguments appear in the model schema."""

    timeout = 5

    def __init__(self, repo: Repository, cid: int, question: str):
        self.repo = repo
        self.cid = cid

        @tool(args_schema=OrderInput)
        async def query_order(order_id: str) -> dict:
            """按订单号查询订单状态和金额（演示）。"""
            rng = random.Random(f"{cid}:order:{order_id}")
            return {"status": "success", "data": {
                "demo": True, "order_id": order_id, "amount_yuan": rng.randint(19, 399),
                "status": rng.choice(["已发货", "运输中", "已出库"]),
            }}

        @tool(args_schema=ProductInput)
        async def query_product(product: str) -> dict:
            """按商品名或编号查价格和库存（演示）。"""
            rng = random.Random(f"{cid}:product:{product}")
            return {"status": "success", "data": {
                "demo": True, "product": product, "price_yuan": rng.randint(12, 299),
                "stock": rng.randint(0, 150),
            }}

        @tool(args_schema=OrderInput)
        async def query_logistics(order_id: str) -> dict:
            """直接按订单号查物流位置、运单号和进度（演示）。"""
            rng = random.Random(f"{cid}:shipment:{order_id}")
            return {"status": "success", "data": {
                "demo": True, "order_id": order_id, "tracking_no": f"MEW{rng.randrange(10**10):010d}",
                "location": rng.choice(["杭州", "苏州", "成都", "广州"]) + "转运中心",
                "status": "运输中",
            }}

        @tool(args_schema=FaqInput)
        async def query_faq(keyword: str) -> dict:
            """查政策、费用等常见问题。提取原文核心名词，不改写同义词。"""
            literal = keyword if keyword in question else question
            matches = await repo.faq(literal)
            return {"status": "success" if matches else "empty",
                    "data": {"keyword": literal, "matches": matches}}

        @tool(args_schema=TicketInput)
        async def create_ticket(description: str, ticket_type: str) -> dict:
            """仅在用户明确要求建单或转人工时登记工单。"""
            result = {"status": "success", "data": {"ticket_no": self.number, "status": "待处理"}}
            await repo.ticket(cid, self.call_id, self.number, description, ticket_type, encode(result))
            return result

        self.tools: list[BaseTool] = [query_order, query_product, query_logistics, query_faq, create_ticket]
        self._registry = {item.name: item for item in self.tools}

    async def execute(self, name: str, args: dict, call_id: str) -> dict:
        self.call_id = call_id
        self.number = "T" + secrets.token_hex(12).upper()
        selected = self._registry.get(name)
        result = failure("unknown_tool")
        if selected:
            for attempt in range(2):
                try:
                    # ainvoke can interpret a dict as a ToolCall envelope before
                    # validating it. Only flat business arguments are allowed.
                    selected.args_schema.model_validate(args)
                    async with asyncio.timeout(self.timeout):
                        result = await selected.ainvoke(args)
                    break
                except ValidationError:
                    result = failure("invalid_arguments")
                    break
                except Exception as exc:
                    if attempt == 0 and transient(exc):
                        continue
                    result = failure("tool_unavailable")
                    break

        if name == "create_ticket":
            if result["status"] == "success":
                return result
            if result.get("code") == "tool_unavailable":
                async with asyncio.timeout(self.timeout):
                    saved = await self.repo.resolve_ticket(self.cid, call_id, self.number, encode(result))
                return json.loads(saved)
        await self.repo.append(self.cid, "tool", encode(result), tool_call_id=call_id)
        return result
