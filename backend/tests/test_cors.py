import pytest
from fastapi.testclient import TestClient

from saraswati_api.main import app, create_app, parse_allowed_origins


def test_default_cors_allows_vite_origin() -> None:
    client = TestClient(app)
    response = client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert response.headers.get("access-control-allow-credentials") == "true"


def test_default_cors_preflight_allows_vite_origin() -> None:
    client = TestClient(app)
    response = client.options(
        "/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert response.headers.get("access-control-allow-credentials") == "true"


def test_default_cors_disallows_unauthorized_origin() -> None:
    client = TestClient(app)
    response = client.get("/health", headers={"Origin": "http://malicious.example.com"})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


def test_default_cors_preflight_rejects_unauthorized_origin() -> None:
    client = TestClient(app)
    response = client.options(
        "/health",
        headers={
            "Origin": "http://malicious.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.headers.get("access-control-allow-origin") is None


def test_custom_cors_origins_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    origins_json = '["https://saraswati.example.com", "http://127.0.0.1:3000"]'
    monkeypatch.setenv("SARASWATI_ALLOWED_ORIGINS", origins_json)
    custom_app = create_app()
    client = TestClient(custom_app)

    allowed_resp = client.get(
        "/health", headers={"Origin": "https://saraswati.example.com"}
    )
    assert allowed_resp.status_code == 200
    assert (
        allowed_resp.headers.get("access-control-allow-origin")
        == "https://saraswati.example.com"
    )

    # Default localhost:5173 is no longer allowed when explicitly overridden
    overridden_resp = client.get(
        "/health", headers={"Origin": "http://localhost:5173"}
    )
    assert "access-control-allow-origin" not in overridden_resp.headers


def test_wildcard_origin_rejected() -> None:
    with pytest.raises(ValueError, match="Wildcard origin"):
        parse_allowed_origins('["*"]')

    with pytest.raises(ValueError, match="Wildcard origin"):
        create_app(allowed_origins=["*"])


def test_invalid_json_env_rejected() -> None:
    with pytest.raises(ValueError, match="Invalid JSON"):
        parse_allowed_origins("not-a-json-string")

    with pytest.raises(ValueError, match="JSON array"):
        parse_allowed_origins('{"origin": "http://localhost:5173"}')
