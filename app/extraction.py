import warnings
from typing import Literal

from langchain_openai import ChatOpenAI
from pydantic import BaseModel


class AfterSales(BaseModel, extra="forbid"):
    order_id: str | None
    request_type: Literal["仅退款", "退货退款", "换货", "补发", "维修", "其他"] | None
    expected_solution: str | None


def build_extractor(model: ChatOpenAI, method: str):
    if method == "json_mode":
        return model.with_structured_output(AfterSales, method="json_mode", include_raw=True)
    if method != "json_schema":
        raise ValueError("Unsupported structured output method")
    # ChatOpenAI warns and switches to function_calling on incompatible models.
    with warnings.catch_warnings():
        warnings.filterwarnings("error", message=".*function_calling.*")
        return model.with_structured_output(
            AfterSales, method="json_schema", strict=True, include_raw=True
        )


def validate_result(result: dict) -> AfterSales:
    raw = result["raw"]
    if result["parsing_error"] or raw.response_metadata.get("finish_reason") != "stop":
        raise ValueError("Incomplete extraction")
    # LangChain's JSON parser can repair a missing brace. Require intact JSON.
    return AfterSales.model_validate_json(raw.content)
