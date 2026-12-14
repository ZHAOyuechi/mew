import json
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from app.config import Settings, build_model
from app.extraction import AfterSales, build_extractor, validate_result
from app.history import AtCapacity, SessionBusy, Sessions, count, prepare
from app.prompts import chat_system, extraction_system


class ChatRequest(BaseModel, extra="forbid"):
    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    message: str = Field(pattern=r"\S")


class ExtractionRequest(BaseModel, extra="forbid"):
    description: str = Field(pattern=r"\S")


Turn = tuple[str, HumanMessage, list[BaseMessage]]


def create_app(
    settings: Settings | None = None, model: ChatOpenAI | None = None
) -> FastAPI:
    app = FastAPI()
    settings = settings or Settings()
    model = model or build_model(settings)
    budget = settings.input_token_budget
    sessions = Sessions(budget)
    system = chat_system()

    web = Path(__file__).with_name("web")
    app.mount("/static", StaticFiles(directory=web), name="static")

    @app.get("/", include_in_schema=False)
    async def chat_page() -> FileResponse:
        return FileResponse(web / "index.html")

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": "invalid_request"})

    async def open_turn(body: ChatRequest) -> AsyncIterator[Turn]:
        user = HumanMessage(content=body.message)
        # Reject before opening a new session could evict an idle conversation.
        if count([system, user]) > budget:
            raise HTTPException(413, "input_too_long")
        try:
            with sessions.open(body.session_id) as history:
                yield body.session_id, user, prepare(system, user, history, budget)
        except SessionBusy:
            raise HTTPException(409, "session_busy") from None
        except AtCapacity:
            raise HTTPException(503, "sessions_full") from None

    @app.post("/chat/stream", response_class=EventSourceResponse)
    async def stream_chat(
        turn: Turn = Depends(open_turn, scope="request"),
    ) -> AsyncIterator[ServerSentEvent]:
        session_id, user, messages = turn
        parts = []
        finish_reasons = set()
        try:
            async for chunk in model.astream(messages):
                if reason := chunk.response_metadata.get("finish_reason"):
                    finish_reasons.add(reason)
                if text := chunk.text:
                    parts.append(text)
                    data = json.dumps({"text": text}, ensure_ascii=False)
                    yield ServerSentEvent(event="token", raw_data=data)
        except Exception:
            # Never expose upstream details. Cancellation still propagates.
            yield ServerSentEvent(event="error", data={"code": "upstream_error"})
            return

        answer = "".join(parts)
        if finish_reasons != {"stop"} or not answer.strip():
            yield ServerSentEvent(event="error", data={"code": "upstream_error"})
            return
        sessions.save(session_id, user, AIMessage(content=answer))
        yield ServerSentEvent(event="done", data={})

    @app.post("/after-sales/extract")
    async def extract(body: ExtractionRequest) -> AfterSales:
        messages = [extraction_system(), HumanMessage(content=body.description)]
        if count(messages) > budget:
            raise HTTPException(413, "input_too_long")
        try:
            extractor = build_extractor(model, settings.structured_output_method)
            return validate_result(await extractor.ainvoke(messages))
        except Exception:
            raise HTTPException(502, "upstream_error") from None

    return app
