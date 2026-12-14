import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from app.chat import decision_budget, stream_turn
from app.config import DatabaseSettings, Settings, build_model
from app.conversations import ClosedSession, Conversations, InvalidSession, Turn
from app.extraction import AfterSales, build_extractor, validate_result
from app.history import SessionBusy, count
from app.prompts import chat_system, extraction_system
from app.repository import Repository


class ChatRequest(BaseModel, extra="forbid"):
    session_id: str | None = Field(default=None, min_length=1, max_length=160)
    message: str = Field(pattern=r"\S")


class HistoryRequest(BaseModel, extra="forbid"):
    session_id: str = Field(min_length=1, max_length=160)


class ExtractionRequest(BaseModel, extra="forbid"):
    description: str = Field(pattern=r"\S")


STORAGE_ERRORS = (SQLAlchemyError, OSError)


def create_app(
    settings: Settings | None = None, model: ChatOpenAI | None = None, repo: Repository | None = None
) -> FastAPI:
    settings = settings or Settings()
    secret = settings.session_secret.get_secret_value() if settings.session_secret else ""
    if len(secret.strip()) < 32:
        raise ValueError("SESSION_SECRET must contain at least 32 characters")
    repo = repo or Repository(DatabaseSettings())
    model = model or build_model(settings)
    budget = settings.input_token_budget
    sessions = Conversations(repo, secret)
    system = chat_system()
    available = decision_budget(repo, budget)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            await repo.close()

    app = FastAPI(lifespan=lifespan)

    web = Path(__file__).with_name("web")
    app.mount("/static", StaticFiles(directory=web), name="static")

    @app.get("/", include_in_schema=False)
    async def chat_page() -> FileResponse:
        return FileResponse(web / "index.html")

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": "invalid_request"})

    @app.exception_handler(InvalidSession)
    async def invalid_session(request: Request, exc: InvalidSession):
        return JSONResponse(status_code=403, content={"detail": "invalid_session"})

    @app.post("/chat/history")
    async def read_history(body: HistoryRequest):
        try:
            return await sessions.history(body.session_id)
        except STORAGE_ERRORS:
            raise HTTPException(503, "storage_unavailable") from None

    async def open_turn(
        body: ChatRequest, request: Request, response: Response
    ) -> AsyncIterator[tuple[Turn, ChatRequest]]:
        if count([system, HumanMessage(body.message)]) > available:
            raise HTTPException(413, "input_too_long")
        try:
            async with sessions.open(body.session_id, request.cookies.get("visitor")) as turn:
                if body.session_id is None:
                    response.set_cookie("visitor", turn.visitor, httponly=True, samesite="lax")
                yield turn, body
        except SessionBusy:
            raise HTTPException(409, "session_busy") from None
        except ClosedSession:
            raise HTTPException(409, "session_closed") from None
        except STORAGE_ERRORS:
            raise HTTPException(503, "storage_unavailable") from None

    @app.post("/chat/stream", response_class=EventSourceResponse)
    async def stream_chat(
        active: tuple[Turn, ChatRequest] = Depends(open_turn, scope="request"),
    ) -> AsyncIterator[ServerSentEvent]:
        turn, body = active
        if body.session_id is None:
            yield ServerSentEvent(event="session", data={"session_id": turn.session_id})
        try:
            async for event, data in stream_turn(model, repo, turn, body.message, budget):
                yield ServerSentEvent(event=event, raw_data=json.dumps(data, ensure_ascii=False))
        except STORAGE_ERRORS:
            yield ServerSentEvent(event="error", data={"code": "storage_unavailable"})
        except Exception:
            yield ServerSentEvent(event="error", data={"code": "upstream_error"})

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
