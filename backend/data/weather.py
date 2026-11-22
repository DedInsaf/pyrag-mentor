"""Forecast retrieval and photo rendering for the same location."""

import hashlib
import io
import random
from datetime import UTC, datetime, timedelta

import httpx
from PIL import Image, ImageDraw, ImageEnhance, ImageOps
from pydantic import BaseModel, Field

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
VARIABLES = (
    "temperature_2m",
    "precipitation_probability",
    "precipitation",
    "weather_code",
    "cloud_cover",
    "is_day",
)
SCENE_VARIABLES = (
    "rain",
    "showers",
    "snowfall",
    "visibility",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
)
MAX_PHOTO = 8 * 1024 * 1024


class Weather(BaseModel):
    time: datetime
    temperature_2m: float
    precipitation_probability: int = Field(ge=0, le=100)
    precipitation: float = Field(ge=0)
    weather_code: int
    cloud_cover: int = Field(ge=0, le=100)
    is_day: bool
    rain: float | None = Field(default=None, ge=0)
    showers: float | None = Field(default=None, ge=0)
    snowfall: float | None = Field(default=None, ge=0)
    visibility: float | None = Field(default=None, ge=0)
    wind_speed_10m: float | None = Field(default=None, ge=0)
    wind_direction_10m: float | None = Field(default=None, ge=0, le=360)
    wind_gusts_10m: float | None = Field(default=None, ge=0)

    @property
    def condition(self) -> str:
        code = self.weather_code
        if code == 0:
            return "ясно"
        if code <= 3:
            return "облачно"
        if code in (45, 48):
            return "туман"
        if code in (71, 73, 75, 77, 85, 86):
            return "снег"
        if code >= 95:
            return "гроза"
        return "дождь"

    @property
    def scene(self) -> "Scene":
        rain = (self.rain or 0) + (self.showers or 0)
        snow = self.snowfall or 0
        if self.precipitation and not (rain or snow):
            if self.condition == "снег":
                snow = self.precipitation * 0.7
            else:
                rain = self.precipitation
        fog = (
            max(0.0, min(0.72, 0.72 * (1 - self.visibility / 6000)))
            if self.visibility is not None
            else (0.5 if self.condition == "туман" else 0.0)
        )
        return Scene(rain_mm=rain, snow_cm=snow, fog=fog)

    @property
    def scene_condition(self) -> str:
        scene = self.scene
        if scene.rain_mm and scene.snow_cm:
            return "Дождь со снегом"
        if self.condition == "гроза":
            return "Гроза"
        if scene.snow_cm:
            return "Сильный снег" if scene.snow_cm >= 1 else "Снег"
        if scene.rain_mm:
            if scene.rain_mm >= 4:
                return "Сильный дождь"
            return "Морось" if scene.rain_mm < 0.3 else "Дождь"
        return self.condition.capitalize()


class Scene(BaseModel):
    rain_mm: float
    snow_cm: float
    fog: float


class ImageGenerationUnavailable(RuntimeError):
    """The local image generator could not run."""


async def forecast_hours(
    latitude: float, longitude: float, hours: list[int]
) -> list[Weather]:
    start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    async with httpx.AsyncClient(timeout=12) as client:
        response = await client.get(
            FORECAST_URL,
            params={
                "latitude": latitude,
                "longitude": longitude,
                "hourly": ",".join((*VARIABLES, *SCENE_VARIABLES)),
                "timezone": "GMT",
                "timeformat": "unixtime",
                "forecast_days": 3,
                "wind_speed_unit": "kmh",
            },
        )
        response.raise_for_status()
        hourly = response.json()["hourly"]
    indices = {timestamp: i for i, timestamp in enumerate(hourly["time"])}
    frames = []
    for offset in hours:
        target = start + timedelta(hours=offset)
        index = indices[int(target.timestamp())]
        values = {key: hourly[key][index] for key in VARIABLES}
        values.update(
            {key: hourly[key][index] for key in SCENE_VARIABLES if key in hourly}
        )
        frames.append(Weather(time=target, **values))
    return frames


async def forecast(latitude: float, longitude: float, hours: int) -> Weather:
    return (await forecast_hours(latitude, longitude, [hours]))[0]


def clean_photo(data: bytes) -> bytes:
    if len(data) > MAX_PHOTO:
        raise ValueError("Максимальный размер фото — 8 МБ")
    with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as source:
        if source.width * source.height > 24_000_000:
            raise ValueError("Максимальное разрешение — 24 мегапикселя")
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((1280, 1280))
        return jpeg(image)


def jpeg(image: Image.Image) -> bytes:
    output = io.BytesIO()
    clean = Image.new("RGB", image.size)
    clean.paste(image)
    clean.save(output, "JPEG", quality=88, optimize=True)
    return output.getvalue()


def render_preview(photo: bytes, weather: Weather) -> bytes:
    """Apply weather effects while retaining the geometry of the source."""
    image = Image.open(io.BytesIO(photo)).convert("RGB")
    scene = weather.scene
    night = 0.65 if not weather.is_day else 1.0
    image = ImageEnhance.Color(image).enhance(1 - weather.cloud_cover * 0.004)
    image = ImageEnhance.Brightness(image).enhance(
        night * (1 - weather.cloud_cover * 0.0025)
    )
    if scene.fog:
        image = Image.blend(image, Image.new("RGB", image.size, "#bcc9cf"), scene.fog)
    if scene.rain_mm or scene.snow_cm:
        rng = random.Random(hashlib.sha256(photo).digest())
        width, height = image.size
        draw = ImageDraw.Draw(image, "RGBA")
        scale = max(0.35, width / 800)
        tilt = min(1.2, (weather.wind_speed_10m or 0) / 30)
        for _ in range(
            min(550, round(65 + scene.rain_mm * 80)) if scene.rain_mm else 0
        ):
            x, y = rng.randrange(width), rng.randrange(height)
            length = rng.uniform(8, 23) * scale
            draw.line((x, y, x + tilt * length, y + length), fill=(213, 234, 255, 140))
        for _ in range(
            min(350, round(40 + scene.snow_cm * 95)) if scene.snow_cm else 0
        ):
            x, y = rng.randrange(width), rng.randrange(height)
            size = rng.uniform(1.6, 5.5) * scale
            draw.ellipse((x, y, x + size, y + size), fill=(245, 250, 255, 175))
    return jpeg(image)


def street_edit_prompt(weather: Weather, recent: list[Weather]) -> str:
    """Describe changes to the photographed surfaces and atmosphere."""
    scene = weather.scene
    rain_total = sum(point.scene.rain_mm for point in recent)
    snow_total = sum(point.scene.snow_cm for point in recent)
    edits = [
        "Edit the attached photograph into a photorealistic view of the same street "
        "at the selected forecast hour. Keep the exact camera viewpoint, framing, "
        "road layout, building geometry, signage and object positions. Change the "
        "physical appearance of existing surfaces, vegetation, sky and light.",
        (
            f"Forecast: {weather.temperature_2m:g} degrees Celsius; "
            f"cloud cover {weather.cloud_cover} percent; "
            f"rain this hour {scene.rain_mm:g} mm; "
            f"snow this hour {scene.snow_cm:g} cm; "
            f"{'daylight' if weather.is_day else 'nighttime'}."
        ),
    ]
    if rain_total > 0:
        rain_effect = (
            "Add shallow puddles in existing low spots near curbs, with soft "
            "reflections of the actual surroundings and subtle splash ripples."
            if rain_total >= 1
            else "Show patchy wetness and a faint sheen without large puddles."
        )
        edits.append(
            "Make existing asphalt and paving visibly wet, especially near curbs. "
            + rain_effect
        )
    if snow_total > 0:
        if weather.temperature_2m <= 0:
            edits.append(
                f"Add a plausible thin layer of fresh snow (about {snow_total:g} cm "
                "recently fallen) on existing roofs, parked cars, grass and pavement "
                "edges. Keep exposed and trafficked surfaces irregular."
            )
        else:
            edits.append(
                "Show wet flakes and traces of melting slush at the road edges. "
                "Keep most travelled surfaces wet and exposed."
            )
    if not (rain_total or snow_total):
        edits.append("Do not introduce new puddles, snow cover or precipitation.")
    if scene.fog:
        edits.append(
            "Show depth-dependent fog: nearby objects stay defined while distant "
            "buildings and the end of the street fade into atmospheric haze."
        )
    gust = max(weather.wind_speed_10m or 0, weather.wind_gusts_10m or 0)
    if gust >= 25:
        edits.append(
            f"Wind gusts around {gust:g} km/h. If foliage is visible, make existing "
            "thin branches and leaves bend subtly in a consistent direction."
        )
    edits.append(
        "Apply lighting and shadows consistently to the whole physical scene. "
        "Avoid lens overlays, stickers, artificial streaks, borders and text. "
        "Output a single edited photo of the original place."
    )
    return "\n".join(edits)


def render_ai(photo: bytes, weather: Weather, recent: list[Weather]) -> bytes:
    """Edit the street photo on this computer using downloaded model weights."""
    from backend.data.local_image import edit_photo

    return edit_photo(photo, street_edit_prompt(weather, recent))
