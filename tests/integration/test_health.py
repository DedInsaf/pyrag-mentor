"""Integration tests for the FastAPI application skeleton."""

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.api.main import create_app
from backend.api.routes import health
from backend.core.config import Settings
from backend.core.constants import APP_VERSION


def test_production_startup_rejects_placeholder(tmp_path: Path) -> None:
    settings = Settings(
        debug=False,
        jwt_secret_key=SecretStr("replace_with_a_long_random_string"),
        log_dir=tmp_path,
    )
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        with TestClient(create_app(settings)):
            pytest.fail("Startup must fail")


def test_readiness_includes_selected_text_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(debug=True, weather_health_llm="huggingface", log_dir=tmp_path)
    with TestClient(create_app(settings)) as client:
        monkeypatch.setattr(health, "text_model_is_cached", lambda _: False)
        missing = client.get("/health")
        assert missing.status_code == 503
        assert missing.json()["services"]["llm"]["error"] == "LocalTextModelNotCached"

        monkeypatch.setattr(health, "text_model_is_cached", lambda _: True)
        ready = client.get("/health")
        assert ready.status_code == 200
        assert ready.json()["services"]["llm"]["healthy"] is True


def test_healthcheck_returns_service_metadata(tmp_path: Path) -> None:
    settings = Settings(
        project_name="PyRAG Mentor Test",
        log_dir=tmp_path,
        cors_origins="http://localhost:8501",
        debug=True,
    )

    with TestClient(create_app(settings)) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "PyRAG Mentor Test",
        "version": APP_VERSION,
        "llm_provider": "yandexgpt",
    }


def test_cors_preflight_is_enabled(tmp_path: Path) -> None:
    settings = Settings(
        log_dir=tmp_path,
        cors_origins="http://localhost:8501",
        debug=True,
    )

    with TestClient(create_app(settings)) as client:
        response = client.options(
            "/healthz",
            headers={
                "Origin": "http://localhost:8501",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:8501"


def test_database_health_is_healthy(tmp_path: Path) -> None:
    settings = Settings(debug=True, log_dir=tmp_path)
    with TestClient(create_app(settings)) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"
    assert response.json()["services"]["database"]["healthy"] is True


def test_frontend_and_styles_are_served(tmp_path: Path) -> None:
    settings = Settings(debug=True, log_dir=tmp_path)
    with TestClient(create_app(settings)) as client:
        page = client.get("/")
        styles = client.get("/static/styles.css")
        script = client.get("/static/app.js")

    assert page.status_code == 200
    assert "Погода в кадре" in page.text
    assert 'id="register-form"' in page.text
    assert styles.status_code == 200
    assert "--accent" in styles.text
    assert script.status_code == 200
    assert '"/auth/register"' in script.text


def test_geocoding_returns_localized_city(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async_client = httpx.AsyncClient

    def upstream(request: httpx.Request) -> httpx.Response:
        assert request.url.params["name"] == "Казань"
        assert request.url.params["language"] == "ru"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "name": "Казань",
                        "latitude": 55.79,
                        "longitude": 49.12,
                        "admin1": "Татарстан",
                        "country": "Россия",
                        "population": 1200000,
                    }
                ]
            },
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: async_client(
            transport=httpx.MockTransport(upstream), **kwargs
        ),
    )
    with TestClient(create_app(Settings(debug=True, log_dir=tmp_path))) as client:
        response = client.get("/weather/geocode", params={"q": " Казань "})
    assert response.status_code == 200
    assert response.json() == [
        {
            "name": "Казань",
            "latitude": 55.79,
            "longitude": 49.12,
            "region": "Татарстан",
            "country": "Россия",
        }
    ]
