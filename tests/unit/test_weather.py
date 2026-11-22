import io
from datetime import UTC, datetime, tzinfo

import httpx
import pytest
from PIL import Image

from backend.data import weather
from backend.retrieval.weather_index import fusion, point_id, tokens


def sample(code: int, day: bool = True) -> weather.Weather:
    return weather.Weather(
        time=datetime.now(UTC),
        temperature_2m=7,
        precipitation_probability=70,
        precipitation=2,
        weather_code=code,
        cloud_cover=83,
        is_day=day,
    )


@pytest.mark.parametrize(
    ("code", "condition"),
    [
        (0, "ясно"),
        (3, "облачно"),
        (45, "туман"),
        (63, "дождь"),
        (73, "снег"),
        (95, "гроза"),
    ],
)
def test_weather_render_preserves_size(code: int, condition: str) -> None:
    forecast = sample(code, False)
    assert forecast.condition == condition
    source = weather.jpeg(Image.new("RGB", (75, 30), "white"))
    result = weather.render_preview(source, forecast)
    assert Image.open(io.BytesIO(result)).size == (75, 30)
    assert result != source
    assert result == weather.render_preview(source, forecast)


def test_upload_cleaning_and_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    original = Image.new("RGB", (10, 10))
    buffer = io.BytesIO()
    original.save(buffer, "JPEG", comment=b"test metadata")
    result = weather.clean_photo(buffer.getvalue())
    assert b"test metadata" not in result
    monkeypatch.setattr(weather, "MAX_PHOTO", 3)
    with pytest.raises(ValueError):
        weather.clean_photo(buffer.getvalue())


def test_rain_and_snow_appear_on_a_flat_photo() -> None:
    photo = weather.jpeg(Image.new("RGB", (320, 240), "#4e6579"))
    forecast = sample(63).model_copy(
        update={"rain": 5, "snowfall": 0.7, "precipitation": 6, "wind_speed_10m": 32}
    )
    assert forecast.scene_condition == "Дождь со снегом"
    assert forecast.scene.rain_mm == 5
    assert forecast.scene.snow_cm == 0.7
    with Image.open(io.BytesIO(weather.render_preview(photo, forecast))) as result:
        minimum, maximum = result.convert("L").getextrema()
    assert isinstance(minimum, int) and isinstance(maximum, int)
    assert maximum - minimum > 55


def test_rank_fusion() -> None:
    assert tokens("КАЗАНЬ, дождь!") == ["казань", "дождь"]
    assert point_id("a") == point_id("a")
    assert point_id("a") != point_id("b")
    assert fusion(["a", "b"], ["c", "b"]) == ["b", "a", "c"]


async def test_forecast_uses_selected_utc_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> "Clock":
            return cls(2026, 1, 1, 15, 30, tzinfo=UTC)

    client = httpx.AsyncClient

    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.params["latitude"] == "55.79"
        assert request.url.params["timeformat"] == "unixtime"
        hour = int(Clock(2026, 1, 1, 18, tzinfo=UTC).timestamp())
        return httpx.Response(
            200,
            json={
                "hourly": {
                    "time": [hour - 3600, hour],
                    "temperature_2m": [5, 6],
                    "precipitation_probability": [0, 60],
                    "precipitation": [0, 1.5],
                    "weather_code": [0, 63],
                    "cloud_cover": [20, 40],
                    "is_day": [1, 0],
                    "rain": [0, 1.5],
                    "snowfall": [0, 0],
                    "wind_speed_10m": [7, 23],
                    "wind_direction_10m": [160, 280],
                }
            },
        )

    monkeypatch.setattr(weather, "datetime", Clock)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    before, result = await weather.forecast_hours(55.79, 49.12, [2, 3])
    assert calls == 1
    assert before.temperature_2m == 5
    assert before.scene.rain_mm == 0
    assert result.temperature_2m == 6
    assert result.condition == "дождь"
    assert not result.is_day
    assert result.scene.rain_mm == 1.5
    assert result.wind_speed_10m == 23
