"""Run the weather equivalent of the course evaluation endpoint."""

import json
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.api.deps import SessionDependency, require_editor
from backend.services.weather import Mode
from backend.services.weather_eval import EvaluationScore, evaluate

router = APIRouter(
    prefix="/eval", tags=["evaluation"], dependencies=[Depends(require_editor)]
)
DATASETS = Path(__file__).resolve().parents[3] / "eval_datasets"


class EvaluationRequest(BaseModel):
    dataset: Literal["city_0_10", "city_1_10", "city_2_10", "city_3_10"] = "city_0_10"
    limit: Annotated[int, Field(ge=1, le=10)] = 1


@router.post("/run", summary="Сравнить восемь режимов на архивной выборке")
async def run(
    item: EvaluationRequest, db: SessionDependency
) -> dict[Mode, EvaluationScore]:
    """Запускает локальный движок правил. Нужна роль editor или admin."""
    try:
        rows = json.loads(
            (DATASETS / f"{item.dataset}.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Архивная выборка недоступна.") from exc
    return await evaluate(db, rows[: item.limit], "rules")
