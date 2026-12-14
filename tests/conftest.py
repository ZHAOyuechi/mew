import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk

from app.config import Settings
from app.main import create_app


class ChatModel:
    def __init__(self):
        self.calls = []
        self.chunks = ["好的", " ", "收到。\n"]
        self.finish_reason = "stop"

    async def astream(self, messages):
        self.calls.append(messages)
        for text in self.chunks:
            if isinstance(text, Exception):
                raise text
            yield AIMessageChunk(content=text)
        if self.finish_reason:
            yield AIMessageChunk(
                content="", response_metadata={"finish_reason": self.finish_reason}
            )


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        openai_base_url="http://127.0.0.1:11434/v1",
        openai_api_key="test-secret",
        openai_model="demo",
        input_token_budget=4096,
        structured_output_method="json_mode",
        chat_thinking=None,
    )


@pytest.fixture
def model():
    return ChatModel()


@pytest.fixture
def app(settings, model):
    return create_app(settings, model)


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client
