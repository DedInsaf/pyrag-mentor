"""Registration, photo forecast, caching, contributions and moderation."""

import asyncio
import io
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.main import create_app
from backend.api.routes import weather as routes
from backend.api.routes import weather_admin
from backend.core.config import Settings
from backend.data.weather import Weather, jpeg, street_edit_prompt
from backend.db.models import Base, KnowledgeBaseEntry, User
from backend.db.session import get_async_session
from backend.db.weather import WeatherReview
from backend.utils.security import create_access_token


async def test_weather_journey(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'isolated.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as db:
        db.add(WeatherReview(id="review", question="Казань снег", draft="Ошибка"))
        db.add(WeatherReview(id="reject", question="Казань дождь", draft="Ошибка"))
        db.add(
            User(
                id="editor",
                email="editor@example.org",
                username="editor",
                hashed_password="unused",
                role="editor",
            )
        )
        await db.commit()

    async def session() -> AsyncIterator[AsyncSession]:
        async with factory() as db:
            yield db

    async def forecast(*args: Any) -> Weather:
        return Weather(
            time=datetime(2026, 1, 1, 11, tzinfo=UTC),
            temperature_2m=-3,
            precipitation_probability=91,
            precipitation=1.3,
            weather_code=73,
            cloud_cover=95,
            is_day=True,
        )

    monkeypatch.setattr(routes, "forecast", forecast)

    async def forecast_hours(
        latitude: float, longitude: float, hours: list[int]
    ) -> list[Weather]:
        point = await forecast()
        return [
            point.model_copy(update={"time": point.time + timedelta(hours=hour)})
            for hour in hours
        ]

    monkeypatch.setattr(routes, "forecast_hours", forecast_hours)

    def generate(photo: bytes, selected: Weather, recent: list[Weather]) -> bytes:
        assert photo.startswith(b"\xff\xd8")
        assert selected.time == datetime(2026, 1, 1, 15, tzinfo=UTC)
        assert [point.time.hour for point in recent] == [13, 14, 15]
        assert "fresh snow" in street_edit_prompt(selected, recent)
        return jpeg(Image.new("RGB", (80, 60), "#e9f1fb"))

    monkeypatch.setattr(routes, "render_ai", generate)
    app = create_app(Settings(log_dir=tmp_path))
    app.dependency_overrides[get_async_session] = session
    editor = {"Authorization": "Bearer " + create_access_token({"sub": "editor"})}
    buffer = io.BytesIO()
    Image.new("RGB", (80, 60), "#305030").save(buffer, "PNG")
    files = {"file": ("park.png", buffer.getvalue(), "image/png")}
    data = {"latitude": 55.79, "longitude": 49.12, "title": "Парк", "hours": 4}
    client = TestClient(app)
    try:
        credentials = {"email": "member@example.org", "password": "StrongPass1"}
        assert (
            client.post(
                "/auth/register", json={**credentials, "username": "member"}
            ).status_code
            == 201
        )
        login = client.post("/auth/login", json=credentials)
        assert login.status_code == 200
        headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        assert client.get("/hitl/uncertain", headers=headers).status_code == 403
        review_url = "/hitl/uncertain/review/confirm"
        correction = {"text": "При снегопаде видимость может ухудшиться."}
        insert_entries = routes.insert_entries
        queued: list[str] = []

        async def check_committed_correction() -> None:
            async with factory() as db:
                review = await db.get(WeatherReview, "review")
                assert review is not None and review.status == "confirmed"
                entry = await db.scalar(
                    select(KnowledgeBaseEntry).where(
                        KnowledgeBaseEntry.answer == correction["text"]
                    )
                )
                assert entry is not None
                queued.append(entry.id)

        monkeypatch.setattr(
            weather_admin, "enqueue_reindex", check_committed_correction
        )

        async def fail_after_insert(*args: Any, **kwargs: Any) -> None:
            await insert_entries(*args, **kwargs)
            raise RuntimeError("test transaction interruption")

        with monkeypatch.context() as patch:
            patch.setattr(routes, "insert_entries", fail_after_insert)
            with pytest.raises(RuntimeError, match="transaction interruption"):
                client.post(review_url, headers=editor, json=correction)
        async with factory() as db:
            pending = await db.get(WeatherReview, "review")
            assert pending is not None and pending.status == "pending"
            assert await db.scalar(select(KnowledgeBaseEntry)) is None
        assert queued == []
        response = client.post(review_url, headers=editor, json=correction)
        assert response.json() == {"status": "confirmed", "memory_inserted": True}
        assert len(queued) == 1
        assert (
            client.post(review_url, headers=editor, json=correction).status_code == 404
        )
        assert client.get("/hitl/stats", headers=editor).json()["confirmed"] == 1
        assert client.post("/hitl/uncertain/reject/reject", headers=editor).json() == {
            "status": "rejected"
        }
        assert client.get("/hitl/stats", headers=editor).json()["rejected"] == 1

        location = {"latitude": 55.79, "longitude": 49.12, "hours": 4}
        batch = client.post("/weather/batch", headers=headers, json=[location] * 50)
        assert batch.status_code == 200 and len(batch.json()) == 50
        with monkeypatch.context() as patch:
            patch.setattr(routes, "AsyncSessionLocal", factory)
            described = client.post(
                "/weather/batch",
                headers=headers,
                json=[
                    {
                        **location,
                        "title": city,
                        "mode": "agents_only",
                        "engine": "rules",
                    }
                    for city in ("Казань", "Москва")
                ],
            )
        assert described.status_code == 200
        for city, row in zip(("Казань", "Москва"), described.json(), strict=True):
            assert row["description"].startswith(city)
            assert row["mode"] == "agents_only"
            assert row["critic_score"] == 10

        async def one_slow_engine(*args: Any) -> dict[str, Any]:
            assert args[3] == "baseline"
            engine = args[4]
            if engine == "huggingface":
                await asyncio.Event().wait()
            return {"engine_used": engine, "critic_score": None}

        with monkeypatch.context() as patch:
            patch.setattr(routes, "ENSEMBLE_TIMEOUT", 0.02)
            patch.setattr(routes, "explain", one_slow_engine)
            compared = client.post(
                "/weather/ensemble",
                headers=headers,
                json={
                    **location,
                    "mode": "baseline",
                    "engines": ["rules", "huggingface"],
                },
            )
        assert compared.status_code == 200
        assert compared.json()["best"]["engine_used"] == "rules"
        assert compared.json()["variants"][1]["error"]
        assert compared.json()["warning"]

        async def scored_candidate(*args: Any) -> dict[str, Any]:
            mode, engine = args[3:5]
            return {
                "mode": mode,
                "engine_used": engine,
                "critic_score": 8 if engine == "rules" else 9,
            }

        with monkeypatch.context() as patch:
            patch.setattr(routes, "explain", scored_candidate)
            compared = client.post(
                "/weather/ensemble",
                headers=headers,
                json={
                    **location,
                    "mode": "agents_only",
                    "engines": ["rules", "huggingface"],
                },
            )
        assert compared.status_code == 200
        assert all(row["mode"] == "agents_only" for row in compared.json()["variants"])
        assert compared.json()["best"]["engine_used"] == "huggingface"
        import_url = "/weather-admin/glossary/import-csv"
        csv = {"file": ("terms.csv", "title,text\nснег,Видимость снижается\n".encode())}
        assert client.post(import_url, headers=headers, files=csv).status_code == 403
        assert client.post(import_url, headers=editor, files=csv).json()["added"] == 1
        assert client.post(import_url, headers=editor, files=csv).json()["added"] == 0
        endpoint = "/weather/forecast"
        timeline = client.post(
            "/weather/timeline", headers=headers, data=data, files=files
        )
        assert timeline.status_code == 200
        payload = timeline.json()
        assert payload["original"]
        assert [frame["hours"] for frame in payload["frames"]] == list(range(1, 13))
        assert all(frame["scene"]["snow_cm"] > 0 for frame in payload["frames"])
        assert (
            client.post(
                endpoint,
                headers=headers,
                files=files,
                data={
                    **data,
                    "image_engine": "ai",
                    "expected_time": "2026-01-01T16:00:00Z",
                },
            ).status_code
            == 409
        )
        generated = client.post(
            endpoint,
            headers=headers,
            files=files,
            data={
                **data,
                "image_engine": "ai",
                "expected_time": "2026-01-01T15:00:00Z",
            },
        )
        assert generated.status_code == 200
        assert generated.json()["image_engine"] == "ai"
        assert generated.json()["image"] != generated.json()["original"]
        assert client.post(endpoint, data=data, files=files).status_code == 401
        assert client.post(endpoint, headers=headers, data=data).status_code == 422
        first = client.post(endpoint, headers=headers, data=data, files=files)
        assert first.status_code == 200, first.text
        result = first.json()
        assert result["condition"] == "снег"
        assert result["image"] != result["original"]
        assert result["cached"] is False
        assert client.post(endpoint, headers=headers, data=data, files=files).json()[
            "cached"
        ]
        assert (
            client.post("/weather/batch", headers=headers, json=[data]).json()[0][
                "condition"
            ]
            == "снег"
        )
        upload = client.post(
            "/weather/places",
            headers=headers,
            data={**data, "publish": True},
            files=files,
        )
        assert upload.status_code == 201, upload.text
        photo = upload.json()
        assert client.get("/weather/places").json() == []
        assert (
            client.get("/hitl/uncertain", headers=editor).json()["photos"][0]["id"]
            == photo["id"]
        )
        url = f"/hitl/photos/{photo['id']}"
        assert client.get(f"{url}/image", headers=editor).content.startswith(
            b"\xff\xd8"
        )
        assert client.post(f"{url}/approved", headers=editor).status_code == 200
        assert client.post(f"{url}/approved", headers=editor).status_code == 404
        assert (
            client.get("/weather/contributions/me", headers=headers).json()["points"]
            == 10
        )
        assert client.get("/weather/places").json()[0]["title"] == "Парк"
        multi = client.post(
            "/weather/multi",
            headers=headers,
            json={
                "place_id": photo["id"],
                "hours": [3, 6, 3],
            },
        )
        assert multi.status_code == 200
        assert [row["hours"] for row in multi.json()] == [3, 6]
        assert client.get(f"/weather/places/{photo['id']}/image").status_code == 200
        assert (
            client.post(
                endpoint, headers=headers, data={"place_id": photo["id"]}
            ).status_code
            == 200
        )
        options = client.get("/weather/options").json()
        assert options["cities"][0]["name"] == "Казань"
        assert set(options["modes"]) == set(
            client.post("/eval/run", headers=editor, json={}).json()
        )
        assert client.post("/eval/run", headers=headers, json={}).status_code == 403

        payload = {
            "latitude": 55.79,
            "longitude": 49.12,
            "title": "Казань",
            "mode": "agents_only",
            "draft": "Погода хорошая.",
        }
        edited = client.post("/weather/explain", headers=headers, json=payload).json()
        assert [step["agent"] for step in edited["reasoning_log"]] == [
            "Validator",
            "Critic",
            "Editor",
            "Validator",
            "Critic",
            "Supervisor",
        ]
        assert edited["description"] != payload["draft"]
        assert edited["review_id"] is None

        payload["mode"] = "tm_hybrid_critic"
        weak = client.post("/weather/explain", headers=headers, json=payload).json()
        assert weak["critic_score"] < 7 and weak["critic_suggestions"]
        review_id = weak["review_id"]
        assert review_id
        assert any(
            item["id"] == review_id
            for item in client.get("/hitl/uncertain", headers=editor).json()[
                "forecasts"
            ]
        )
        correction_path = f"/hitl/uncertain/{review_id}/confirm"
        assert (
            client.post(correction_path, headers=headers, json=correction).status_code
            == 403
        )
        assert (
            client.post(correction_path, headers=editor, json=correction).status_code
            == 200
        )
        rerun = client.post("/weather/explain", headers=headers, json=payload).json()
        assert rerun["review_id"] is None
        assert (
            client.get("/hitl/uncertain/stats", headers=editor).json()["confirmed"] == 2
        )
        demo_payload = {**location, "title": "Казань"}
        assert (
            client.post("/hitl/demo", headers=headers, json=demo_payload).status_code
            == 403
        )
        demo = client.post("/hitl/demo", headers=editor, json=demo_payload)
        assert demo.status_code == 200, demo.text
        ledger = demo.json()
        assert ledger["critic_score"] < 7
        assert [
            step["attempt"]
            for step in ledger["reasoning_log"]
            if step["agent"] == "Editor"
        ] == [1, 2]
        assert ledger["reasoning_log"][-1]["stopped_reason"] == "rollback_regression"
        assert ledger["reasoning_log"][-1]["final_passed"] is False
        assert ledger["review_id"] in {
            entry["id"]
            for entry in client.get("/hitl/uncertain", headers=editor).json()[
                "forecasts"
            ]
        }
        assert (
            client.post(
                f"/hitl/uncertain/{ledger['review_id']}/reject", headers=editor
            ).status_code
            == 200
        )
    finally:
        client.close()
        await engine.dispose()
