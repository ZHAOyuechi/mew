from typing import Annotated, Any, Literal, Self

from langchain_openai import ChatOpenAI
from pydantic import (
    HttpUrl,
    ModelWrapValidatorHandler,
    PositiveInt,
    SecretStr,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    mysql_database: str = "mew"
    mysql_port: PositiveInt = 13306
    mysql_user: str = "mew_app"
    mysql_password: SecretStr

    @field_validator("mysql_password")
    @classmethod
    def require_password(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("MYSQL_PASSWORD is required")
        return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    openai_base_url: HttpUrl
    openai_model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    openai_api_key: SecretStr
    structured_output_method: Literal["json_mode", "json_schema"] = "json_mode"
    input_token_budget: PositiveInt = 4096
    chat_thinking: Literal["enabled", "disabled"] | None = None
    session_secret: SecretStr | None = None

    @field_validator("openai_api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("API key must not be blank")
        return value

    @model_validator(mode="wrap")
    @classmethod
    def redact_validation_inputs(
        cls, data: Any, handler: ModelWrapValidatorHandler[Self]
    ) -> Self:
        try:
            return handler(data)
        except ValidationError as error:
            details = error.errors(include_input=False, include_url=False)
            redacted = ValidationError.from_exception_data(
                error.title, details, hide_input=True
            )
        # Raise outside the handler so the original error is not chained.
        raise redacted


def build_model(settings: Settings) -> ChatOpenAI:
    extra_body = (
        {"thinking": {"type": settings.chat_thinking}}
        if settings.chat_thinking is not None
        else None
    )
    return ChatOpenAI(
        base_url=str(settings.openai_base_url),
        model=settings.openai_model,
        api_key=settings.openai_api_key,
        use_responses_api=False,
        extra_body=extra_body,
    )
