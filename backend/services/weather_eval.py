"""Evaluate weather modes on held-out observations."""

import re
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sacrebleu.metrics.chrf import CHRF
from sqlalchemy.ext.asyncio import AsyncSession

from backend.data.weather import Weather
from backend.services.weather import MODES, Engine, EngineUnavailable, Mode, explain


class EvaluationScore(BaseModel):
    count: int
    failed: int
    temperature_accuracy: float | None
    condition_accuracy: float | None
    chrf: float | None


async def evaluate(
    db: AsyncSession, rows: list[dict[str, Any]], engine: Engine
) -> dict[Mode, EvaluationScore]:
    results: dict[Mode, EvaluationScore] = {}
    for mode in MODES:
        outputs, refs, temps, conditions = [], [], [], []
        for row in rows:
            time = datetime.fromisoformat(row["time"]).replace(tzinfo=UTC)
            data = Weather(
                time=time,
                temperature_2m=row["temperature"],
                precipitation_probability=0,
                precipitation=row["precipitation"],
                weather_code=row["code"],
                cloud_cover=0,
                is_day=6 <= time.hour < 18,
            )
            try:
                result = await explain(db, data, row["city"], mode, engine, True)
            except EngineUnavailable:
                continue
            text = result["description"]
            outputs.append(text)
            refs.append(row["reference"])
            temperatures = re.findall(r"(-?\d+(?:[.,]\d+)?)\s*°\s*C", text)
            temps.append(
                any(
                    float(value.replace(",", ".")) == row["temperature"]
                    for value in temperatures
                )
            )
            conditions.append(data.condition in text.casefold())
        results[mode] = EvaluationScore.model_validate(
            {
                "count": len(outputs),
                "failed": len(rows) - len(outputs),
                "temperature_accuracy": sum(temps) / len(temps) if temps else None,
                "condition_accuracy": (
                    sum(conditions) / len(conditions) if conditions else None
                ),
                "chrf": CHRF().corpus_score(outputs, [refs]).score if outputs else None,
            }
        )
    return results
