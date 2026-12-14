import pytest

PATH = "/after-sales/extract"


@pytest.mark.parametrize("body", [
    {},
    {"description": " \t\n"},
    {"description": 123},
    {"description": "private", "session_id": "demo"},
])
def test_invalid_description(client, body):
    response = client.post(PATH, json=body)
    assert response.status_code == 422
    assert "private" not in response.text


def test_extraction_checks_budget_before_invoking_model(client):
    response = client.post(PATH, json={"description": "问" * 4096})
    assert response.status_code == 413
