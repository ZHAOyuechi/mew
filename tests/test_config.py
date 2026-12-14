import os

import pytest
from pydantic import ValidationError

from app.config import Settings, build_model


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path):
    prefixes = ("OPENAI_", "LANGCHAIN_", "LANGSMITH_")
    setting_names = {"STRUCTURED_OUTPUT_METHOD", "INPUT_TOKEN_BUDGET", "CHAT_THINKING"}
    for name in os.environ:
        if name.upper().startswith(prefixes) or name.upper() in setting_names:
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def settings(tmp_path):
    (tmp_path / ".env").write_text(
        "OPENAI_BASE_URL=http://127.0.0.1:11434/v1\n"
        "OPENAI_MODEL=demo\n"
        "OPENAI_API_KEY=test-secret\n",
        encoding="utf-8",
    )
    return Settings()


def test_env(settings):
    assert settings.input_token_budget == 4096
    assert "test-secret" not in repr(settings)
    model = build_model(settings)
    assert model.model_name == "demo"
    assert model.use_responses_api is False
    assert model.openai_api_base == "http://127.0.0.1:11434/v1"
    assert model.openai_api_key.get_secret_value() == "test-secret"


def test_empty_configuration_reports_required_fields():
    with pytest.raises(ValidationError) as exc_info:
        Settings()

    assert {error["loc"] for error in exc_info.value.errors(include_input=False)} == {
        ("openai_base_url",),
        ("openai_model",),
        ("openai_api_key",),
    }


def test_partial_configuration_redacts_key_from_structured_errors(tmp_path):
    (tmp_path / ".env").write_text(
        "OPENAI_BASE_URL=http://127.0.0.1:11434/v1\n"
        "OPENAI_API_KEY=partial-config-test-secret\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError) as exc_info:
        Settings()

    error = exc_info.value
    assert {(item["loc"], item["type"]) for item in error.errors()} == {
        (("openai_model",), "missing"),
    }
    assert "partial-config-test-secret" not in repr(error.errors())
    assert "partial-config-test-secret" not in error.json()
    assert error.__context__ is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OPENAI_BASE_URL", " "),
        ("OPENAI_BASE_URL", "not-a-url"),
        ("OPENAI_MODEL", " "),
        ("OPENAI_API_KEY", " "),
    ],
)
def test_invalid_connection_settings_are_rejected(settings, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as exc_info:
        Settings()

    assert exc_info.value.errors(include_input=False)[0]["loc"] == (name.lower(),)


@pytest.mark.parametrize("method", ["json_mode", "json_schema"])
def test_valid_structured_output_methods(settings, monkeypatch, method):
    monkeypatch.setenv("STRUCTURED_OUTPUT_METHOD", method)
    assert Settings().structured_output_method == method


def test_invalid_structured_output_method_hides_input(settings, monkeypatch):
    monkeypatch.setenv("STRUCTURED_OUTPUT_METHOD", "unexpected-secret-value")
    with pytest.raises(ValidationError) as exc_info:
        Settings()

    message = str(exc_info.value)
    assert "structured_output_method" in message
    assert "unexpected-secret-value" not in message
    assert "test-secret" not in message
    assert "unexpected-secret-value" not in repr(exc_info.value.errors())
    assert "unexpected-secret-value" not in exc_info.value.json()


@pytest.mark.parametrize("budget", ["0", "-1"])
def test_nonpositive_budget_is_rejected(settings, monkeypatch, budget):
    monkeypatch.setenv("INPUT_TOKEN_BUDGET", budget)
    with pytest.raises(ValidationError) as exc_info:
        Settings()

    assert exc_info.value.errors(include_input=False)[0]["loc"] == ("input_token_budget",)


def test_positive_budget_overrides_default(settings, monkeypatch):
    monkeypatch.setenv("INPUT_TOKEN_BUDGET", "1")
    assert Settings().input_token_budget == 1


@pytest.mark.parametrize("mode", ["enabled", "disabled"])
def test_thinking_mode_is_forwarded(settings, monkeypatch, mode):
    monkeypatch.setenv("CHAT_THINKING", mode)
    assert build_model(Settings()).extra_body == {"thinking": {"type": mode}}


def test_thinking_extension_is_omitted_by_default(settings):
    assert build_model(settings).extra_body is None


def test_invalid_thinking_mode_is_rejected(settings, monkeypatch):
    monkeypatch.setenv("CHAT_THINKING", "unsupported")
    with pytest.raises(ValidationError) as exc_info:
        Settings()

    assert exc_info.value.errors(include_input=False)[0]["loc"] == ("chat_thinking",)
