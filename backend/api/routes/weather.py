"""Forecasts, contributed photos, and moderation."""

import asyncio
import base64
import hashlib
import logging
import os
from datetime import datetime
from typing import Annotated, Any, Literal, cast

import httpx
from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from PIL import Image
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from backend.api.deps import CurrentUser, SessionDependency, require_editor
from backend.api.routes.weather_admin import (
    Entry,
    finish,
    insert_entries,
    save_correction,
)
from backend.core.constants import WEATHER_CITIES
from backend.data.weather import (
    MAX_PHOTO,
    ImageGenerationUnavailable,
    Scene,
    Weather,
    clean_photo,
    forecast,
    forecast_hours,
    render_ai,
    render_preview,
)
from backend.db.models import User
from backend.db.session import AsyncSessionLocal
from backend.db.weather import PlacePhoto, WeatherReview
from backend.services.weather import (
    MODES,
    Engine,
    EngineUnavailable,
    Mode,
    demonstrate_hitl,
    explain,
)

router = APIRouter()
logger = logging.getLogger(__name__)
EditorUser = Annotated[User, Depends(require_editor)]
Latitude = Annotated[float, Form(ge=-90, le=90)]
Longitude = Annotated[float, Form(ge=-180, le=180)]
Title = Annotated[str, Form(min_length=1, max_length=120)]
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
ENSEMBLE_TIMEOUT = 90


class CityMatch(BaseModel):
    name: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    region: str | None = Field(default=None, validation_alias="admin1")
    country: str | None = None


CITY_MATCHES = TypeAdapter(list[CityMatch])


class WeatherOptions(BaseModel):
    cities: list[CityMatch]
    modes: tuple[Mode, ...]


class ForecastLocation(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    title: str = Field(default="Локация", min_length=1, max_length=120)
    hours: int = Field(default=3, ge=1, le=48)


class WeatherExplanationRequest(ForecastLocation):
    mode: Mode = "full"
    engine: Engine = "rules"
    draft: str | None = Field(default=None, min_length=1, max_length=4000)


class Explanation(BaseModel):
    description: str
    mode: Mode
    engine_used: Engine
    cached: bool
    reasoning_log: list[dict[str, Any]]
    critic_score: float | None = None
    critic_suggestions: list[str] = Field(default_factory=list)
    context: list[str]
    review_id: str | None = None


class PhotoForecast(Explanation):
    forecast: Weather
    condition: str
    image_engine: Literal["preview", "ai"]
    original: str
    image: str


@router.get("/weather/options", tags=["forecast"], summary="Города и режимы")
async def options() -> WeatherOptions:
    return WeatherOptions(
        cities=[
            CityMatch(name=name, latitude=latitude, longitude=longitude)
            for name, (latitude, longitude) in WEATHER_CITIES.items()
        ],
        modes=MODES,
    )


@router.post(
    "/weather/explain",
    response_model=Explanation,
    tags=["forecast"],
    summary="Получить текстовый прогноз или проверить черновик",
)
async def explain_weather(
    item: WeatherExplanationRequest, user: CurrentUser, db: SessionDependency
) -> dict[str, Any]:
    """Возвращает журнал агентов и номер записи HITL при низкой оценке."""
    try:
        weather = await forecast(item.latitude, item.longitude, item.hours)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, "Погодный сервис временно недоступен") from exc
    try:
        return await explain(
            db, weather, item.title, item.mode, item.engine, True, draft=item.draft
        )
    except EngineUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@router.post(
    "/hitl/demo",
    response_model=Explanation,
    tags=["hitl"],
    summary="Показать переход к редактору после двух попыток",
)
async def hitl_demo(
    item: ForecastLocation, editor: EditorUser, db: SessionDependency
) -> dict[str, Any]:
    """Два учебных черновика Editor проверяются по реальным погодным данным."""
    try:
        weather = await forecast(item.latitude, item.longitude, item.hours)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, "Погодный сервис временно недоступен") from exc
    return await demonstrate_hitl(db, weather, item.title)


@router.get("/weather/geocode", response_model=list[CityMatch], tags=["forecast"])
async def geocode(
    q: Annotated[str, Query(min_length=2, max_length=100)],
) -> list[CityMatch]:
    """Resolve the shooting location without requiring manual coordinates."""
    if len(q.strip()) < 2:
        return []
    try:
        async with httpx.AsyncClient(timeout=7.0) as client:
            response = await client.get(
                GEOCODING_URL, params={"name": q.strip(), "language": "ru", "count": 6}
            )
            response.raise_for_status()
        return CITY_MATCHES.validate_python(response.json().get("results", []))
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise HTTPException(
            502, "Поиск города недоступен. Можно ввести координаты вручную."
        ) from exc


async def read_photo(file: UploadFile) -> bytes:
    try:
        return await asyncio.to_thread(clean_photo, await file.read(MAX_PHOTO + 1))
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(
            422, "Выберите корректное фото JPEG, PNG или WebP до 8 МБ"
        ) from exc


def place_metadata(photo: PlacePhoto) -> dict[str, Any]:
    return {
        "id": photo.id,
        "title": photo.title,
        "latitude": photo.latitude,
        "longitude": photo.longitude,
        "status": photo.status,
    }


@router.get("/weather/places")
async def places(db: SessionDependency, q: str = "") -> list[dict[str, Any]]:
    result = await db.scalars(
        select(PlacePhoto)
        .where(
            PlacePhoto.status == "approved",
            PlacePhoto.title.icontains(q[:120], autoescape=True),
        )
        .order_by(PlacePhoto.created.desc())
        .limit(100)
    )
    return [place_metadata(photo) for photo in result]


@router.get("/weather/places/{photo_id}/image")
async def photo_image(photo_id: str, db: SessionDependency) -> Response:
    photo = await db.get(PlacePhoto, photo_id)
    if photo is None or photo.status != "approved":
        raise HTTPException(404)
    return Response(photo.content, media_type="image/jpeg")


@router.post("/weather/places", status_code=201)
async def contribute(
    user: CurrentUser,
    db: SessionDependency,
    title: Title,
    latitude: Latitude,
    longitude: Longitude,
    file: UploadFile,
    publish: Annotated[bool, Form()],
) -> dict[str, Any]:
    if not publish or not title.strip():
        raise HTTPException(422, "Подтвердите публикацию и заполните название")
    image = await read_photo(file)
    digest = hashlib.sha256(image).hexdigest()
    existing = await db.scalar(
        select(PlacePhoto).where(
            PlacePhoto.owner == user.id,
            PlacePhoto.digest == digest,
            PlacePhoto.status.in_(["pending", "approved"]),
        )
    )
    if existing:
        return place_metadata(existing)
    photo = PlacePhoto(
        owner=user.id,
        title=title.strip(),
        latitude=latitude,
        longitude=longitude,
        content=image,
        digest=digest,
    )
    db.add(photo)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Фото уже отправлено") from exc
    return place_metadata(photo)


@router.get("/weather/contributions/me")
async def contributions(user: CurrentUser, db: SessionDependency) -> dict[str, Any]:
    rows = (
        await db.scalars(
            select(PlacePhoto)
            .where(PlacePhoto.owner == user.id)
            .order_by(PlacePhoto.created.desc())
        )
    ).all()
    approved = sum(photo.status == "approved" for photo in rows)
    return {
        "points": approved * 10,
        "photos": [place_metadata(photo) for photo in rows],
    }


async def forecast_photo(
    db: SessionDependency,
    file: UploadFile | None,
    place_id: str | None,
    latitude: float | None,
    longitude: float | None,
    title: str,
) -> tuple[bytes, str, float, float]:
    if bool(file) == bool(place_id):
        raise HTTPException(422, "Выберите одно фото или место из каталога")
    if file is not None:
        if latitude is None or longitude is None:
            raise HTTPException(422, "Укажите координаты места съёмки")
        return await read_photo(file), title, latitude, longitude
    place = await db.get(PlacePhoto, place_id)
    if place is None or place.status != "approved":
        raise HTTPException(404, "Место не найдено")
    return place.content, place.title, place.latitude, place.longitude


class TimelineFrame(BaseModel):
    hours: int
    forecast: Weather
    condition: str
    scene: Scene


class Timeline(BaseModel):
    title: str
    original: str
    frames: list[TimelineFrame]


@router.post("/weather/timeline", tags=["forecast"])
async def timeline(
    user: CurrentUser,
    db: SessionDependency,
    latitude: Annotated[float | None, Form(ge=-90, le=90)] = None,
    longitude: Annotated[float | None, Form(ge=-180, le=180)] = None,
    title: Title = "Локация",
    file: Annotated[UploadFile | None, File()] = None,
    place_id: Annotated[str | None, Form()] = None,
) -> Timeline:
    image, title, lat, lon = await forecast_photo(
        db, file, place_id, latitude, longitude, title
    )
    hours = list(range(1, 13))
    try:
        forecasts = await forecast_hours(lat, lon, hours)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, "Погодный сервис временно недоступен") from exc
    return Timeline(
        title=title,
        original=base64.b64encode(image).decode(),
        frames=[
            TimelineFrame(
                hours=hour,
                forecast=point,
                condition=point.scene_condition,
                scene=point.scene,
            )
            for hour, point in zip(hours, forecasts, strict=True)
        ],
    )


@router.post("/weather/forecast", response_model=PhotoForecast, tags=["forecast"])
async def visualize(
    user: CurrentUser,
    db: SessionDependency,
    latitude: Annotated[float | None, Form(ge=-90, le=90)] = None,
    longitude: Annotated[float | None, Form(ge=-180, le=180)] = None,
    hours: Annotated[int, Form(ge=1, le=48)] = 3,
    title: Title = "Локация",
    file: Annotated[UploadFile | None, File()] = None,
    place_id: Annotated[str | None, Form()] = None,
    image_engine: Annotated[Literal["preview", "ai"], Form()] = "preview",
    mode: Annotated[Mode | None, Form()] = None,
    engine: Annotated[Engine, Form()] = "rules",
    strict_engine: Annotated[bool, Form()] = False,
    expected_time: Annotated[datetime | None, Form()] = None,
) -> dict[str, Any]:
    image, title, latitude, longitude = await forecast_photo(
        db, file, place_id, latitude, longitude, title
    )
    selected = mode or os.getenv("EVAL_MODE", "full")
    if selected not in MODES:
        raise HTTPException(422, "Неизвестный режим")
    try:
        if image_engine == "ai":
            recent = await forecast_hours(
                latitude, longitude, list(range(max(1, hours - 2), hours + 1))
            )
            weather = recent[-1]
        else:
            weather = await forecast(latitude, longitude, hours)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, "Погодный сервис временно недоступен") from exc
    if expected_time is not None and weather.time != expected_time:
        raise HTTPException(409, "Час прогноза изменился. Обновите шкалу времени.")
    try:
        if image_engine == "ai":
            result = await asyncio.to_thread(render_ai, image, weather, recent)
        else:
            result = await asyncio.to_thread(render_preview, image, weather)
    except ImageGenerationUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        logger.warning("Weather image rendering failed: %s", type(exc).__name__)
        raise HTTPException(503, "Не удалось обработать фото.") from exc
    try:
        details = await explain(
            db, weather, title, cast(Mode, selected), engine, strict_engine
        )
    except EngineUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    return {
        **details,
        "forecast": weather.model_dump(mode="json"),
        "condition": weather.condition,
        "image_engine": image_engine,
        "original": base64.b64encode(image).decode(),
        "image": base64.b64encode(result).decode(),
    }


@router.get("/hitl/uncertain", tags=["hitl"])
async def pending(editor: EditorUser, db: SessionDependency) -> dict[str, Any]:
    photos = await db.scalars(
        select(PlacePhoto).where(PlacePhoto.status == "pending").limit(100)
    )
    reviews = await db.scalars(
        select(WeatherReview).where(WeatherReview.status == "pending").limit(100)
    )
    return {
        "photos": [place_metadata(photo) for photo in photos],
        "forecasts": [
            {"id": row.id, "question": row.question, "draft": row.draft}
            for row in reviews
        ],
    }


@router.get("/hitl/photos/{photo_id}/image")
async def moderation_image(
    photo_id: str, editor: EditorUser, db: SessionDependency
) -> Response:
    photo = await db.get(PlacePhoto, photo_id)
    if photo is None:
        raise HTTPException(404)
    return Response(photo.content, media_type="image/jpeg")


@router.post("/hitl/photos/{photo_id}/{decision}")
async def moderate_photo(
    photo_id: str,
    decision: Literal["approved", "rejected"],
    editor: EditorUser,
    db: SessionDependency,
) -> dict[str, str]:
    changed = await db.scalar(
        update(PlacePhoto)
        .where(
            PlacePhoto.id == photo_id,
            PlacePhoto.status == "pending",
        )
        .values(status=decision)
        .returning(PlacePhoto.id)
    )
    if not changed:
        raise HTTPException(404)
    await db.commit()
    return {"status": decision}


class Correction(BaseModel):
    text: str = Field(min_length=5, max_length=4000)


@router.post("/hitl/uncertain/{review_id}/confirm", tags=["hitl"])
async def confirm(
    review_id: str,
    correction: Correction,
    editor: EditorUser,
    db: SessionDependency,
) -> dict[str, Any]:
    question = await db.scalar(
        update(WeatherReview)
        .where(
            WeatherReview.id == review_id,
            WeatherReview.status == "pending",
        )
        .values(status="confirmed")
        .returning(WeatherReview.question)
    )
    if question is None:
        raise HTTPException(404)
    inserted = await insert_entries(
        db, "memory", [Entry(title=question, text=correction.text)]
    )
    await finish(db, "memory", inserted)
    return {"status": "confirmed", "memory_inserted": bool(inserted)}


@router.post("/hitl/uncertain/{review_id}/reject", tags=["hitl"])
async def reject(
    review_id: str, editor: EditorUser, db: SessionDependency
) -> dict[str, str]:
    changed = await db.scalar(
        update(WeatherReview)
        .where(
            WeatherReview.id == review_id,
            WeatherReview.status == "pending",
        )
        .values(status="rejected")
        .returning(WeatherReview.id)
    )
    if not changed:
        raise HTTPException(404)
    await db.commit()
    return {"status": "rejected"}


@router.get("/hitl/stats", include_in_schema=False)
@router.get("/hitl/uncertain/stats", tags=["hitl"])
async def stats(editor: EditorUser, db: SessionDependency) -> dict[str, int]:
    rows = await db.execute(
        select(WeatherReview.status, func.count()).group_by(WeatherReview.status)
    )
    return {
        "pending": 0,
        "confirmed": 0,
        "rejected": 0,
        **{status: count for status, count in rows},
    }


@router.post("/hitl/save-correction", status_code=201, tags=["hitl"])
async def manual_correction(
    entry: Entry, editor: EditorUser, db: SessionDependency
) -> dict[str, str]:
    return await save_correction(entry, db)


class BatchLocation(ForecastLocation):
    hours: int = Field(ge=1, le=48)
    mode: Mode | None = None
    engine: Engine = "rules"


@router.post("/weather/batch", tags=["forecast"])
async def batch(
    items: Annotated[list[BatchLocation], Body(min_length=1, max_length=50)],
    user: CurrentUser,
) -> list[dict[str, Any]]:
    async def get_one(item: BatchLocation) -> dict[str, Any]:
        try:
            result = await forecast(item.latitude, item.longitude, item.hours)
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            return {"error": "Прогноз недоступен"}
        weather_data = {
            "forecast": result.model_dump(mode="json"),
            "condition": result.condition,
        }
        if item.mode is None:
            return weather_data
        try:
            async with (
                AsyncSessionLocal() as session,
                asyncio.timeout(ENSEMBLE_TIMEOUT),
            ):
                details = await explain(
                    session, result, item.title, item.mode, item.engine, True
                )
        except (EngineUnavailable, TimeoutError):
            return {**weather_data, "error": "Текстовый движок недоступен"}
        return {**weather_data, **details}

    result = []
    for offset in range(0, len(items), 4):
        result.extend(
            await asyncio.gather(
                *(get_one(item) for item in items[offset : offset + 4])
            )
        )
    return result


class MultipleHorizons(BaseModel):
    place_id: str = Field(min_length=1, max_length=36)
    hours: list[Annotated[int, Field(ge=1, le=48)]] = Field(min_length=1, max_length=6)


@router.post("/weather/multi", tags=["forecast"])
async def multiple_horizons(
    request: MultipleHorizons,
    user: CurrentUser,
    db: SessionDependency,
) -> list[dict[str, Any]]:
    place = await db.get(PlacePhoto, request.place_id)
    if place is None or place.status != "approved":
        raise HTTPException(404, "Место не найдено")
    results: list[dict[str, Any]] = []
    for hours in dict.fromkeys(request.hours):
        try:
            value = await forecast(place.latitude, place.longitude, hours)
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            results.append({"hours": hours, "error": "Прогноз недоступен"})
            continue
        picture = await asyncio.to_thread(render_preview, place.content, value)
        results.append(
            {
                "hours": hours,
                "forecast": value.model_dump(mode="json"),
                "condition": value.condition,
                "image": base64.b64encode(picture).decode(),
            }
        )
    return results


class EnsembleLocation(ForecastLocation):
    hours: int = Field(ge=1, le=48)
    mode: Mode = "full"
    engines: list[Engine] = Field(min_length=2, max_length=4)


@router.post("/weather/ensemble", tags=["forecast"])
async def ensemble(item: EnsembleLocation, user: CurrentUser) -> dict[str, Any]:
    engines = list(dict.fromkeys(item.engines))
    if len(engines) < 2:
        raise HTTPException(422, "Выберите минимум два разных движка")
    try:
        weather = await forecast(item.latitude, item.longitude, item.hours)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, "Прогноз недоступен") from exc

    async def candidate(engine: Engine) -> dict[str, Any]:
        async with AsyncSessionLocal() as session:
            try:
                async with asyncio.timeout(ENSEMBLE_TIMEOUT):
                    return await explain(
                        session, weather, item.title, item.mode, engine, True
                    )
            except (EngineUnavailable, TimeoutError):
                return {"engine_used": engine, "error": "Движок недоступен"}

    variants = await asyncio.gather(*(candidate(engine) for engine in engines))
    successful = [row for row in variants if "error" not in row]
    scored = [row for row in successful if row.get("critic_score") is not None]
    best = (
        max(scored, key=lambda row: row["critic_score"])
        if scored
        else next(iter(successful), None)
    )
    return {
        "variants": variants,
        "best": best,
        "warning": None if scored else "Сопоставимые оценки критика отсутствуют",
    }
