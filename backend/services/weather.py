"""Run reproducible combinations of weather data, retrieval and agents."""

import asyncio
import hashlib
import json
import os
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.base import Agent
from backend.agents.critic import Critic
from backend.agents.editor import Editor
from backend.agents.supervisor import Supervisor
from backend.agents.weather_rules import (
    DemoRevisionEditor,
    WeatherRuleCritic,
    WeatherRuleEditor,
)
from backend.core.config import get_settings
from backend.core.constants import CRITIC_PASS_THRESHOLD
from backend.data.weather import Weather
from backend.db.models import GlossaryEntry, ResponseCache
from backend.db.weather import WeatherReview
from backend.retrieval.tm_lora import ADAPTER, search_tm
from backend.retrieval.weather_index import index

Mode = Literal[
    "baseline",
    "glossary",
    "tm",
    "tm_hybrid",
    "tm_lora",
    "agents_only",
    "tm_hybrid_critic",
    "tm_hybrid_editor",
    "full",
]
Engine = Literal["rules", "auto", "yandexgpt", "huggingface"]
MODES: tuple[Mode, ...] = (
    "baseline",
    "glossary",
    "tm",
    "tm_hybrid",
    "tm_lora",
    "agents_only",
    "tm_hybrid_critic",
    "tm_hybrid_editor",
    "full",
)
LIMIT = asyncio.Semaphore(4)


class EngineUnavailable(RuntimeError):
    pass


class WeatherWriter(Agent):
    async def process(self, state: dict[str, Any]) -> dict[str, Any]:
        state["answer"] = await self._call_llm(state["prompt"])
        return state


async def store_review(
    db: AsyncSession, key: str, question: str, draft: str
) -> str | None:
    insert = (
        sqlite_insert if db.bind and db.bind.dialect.name == "sqlite" else pg_insert
    )
    await db.execute(
        insert(WeatherReview)
        .values(id=key, question=question, draft=draft)
        .on_conflict_do_nothing(index_elements=[WeatherReview.id])
    )
    status = await db.scalar(
        select(WeatherReview.status).where(WeatherReview.id == key)
    )
    return key if status == "pending" else None


async def demonstrate_hitl(
    db: AsyncSession, weather: Weather, label: str
) -> dict[str, Any]:
    question = (
        f"{label}: как будет выглядеть улица? Прогноз на {weather.time:%d.%m %H:%M %Z}."
    )
    state = await Supervisor(
        max_iterations=2,
        critic=WeatherRuleCritic(weather),
        editor=DemoRevisionEditor(weather),
    ).process(
        {"answer": "Погода хорошая.", "question": question, "sources": ["Open-Meteo"]}
    )
    review_id = None
    if not state["supervisor_final"]:
        review_id = await store_review(db, uuid4().hex, question, state["answer"])
    await db.commit()
    return {
        "description": state["answer"],
        "engine_used": "rules",
        "mode": "agents_only",
        "cached": False,
        "reasoning_log": state["reasoning_log"],
        "critic_score": state["critic_score"],
        "critic_suggestions": state["critic_suggestions"],
        "context": [],
        "review_id": review_id,
    }


async def explain(
    db: AsyncSession,
    weather: Weather,
    label: str,
    mode: Mode,
    engine: Engine,
    strict: bool,
    draft: str | None = None,
) -> dict[str, Any]:
    async with LIMIT:
        return await _explain(db, weather, label, mode, engine, strict, draft)


async def _explain(
    db: AsyncSession,
    weather: Weather,
    label: str,
    mode: Mode,
    engine: Engine,
    strict: bool,
    draft: str | None,
) -> dict[str, Any]:
    settings = get_settings()
    target = engine
    if engine == "auto":
        target = (
            "yandexgpt"
            if settings.yandex_api_key and settings.yandex_folder_id
            else "huggingface"
        )
    facts = weather.model_dump(mode="json")
    adapter_version = None
    if mode == "tm_lora":
        try:
            adapter_version = ADAPTER.stat().st_mtime_ns
        except FileNotFoundError as exc:
            raise EngineUnavailable("Сначала обучите адаптер TM LoRA.") from exc
    key = hashlib.sha256(
        json.dumps(
            ["weather-v2", facts, label, mode, target, strict, draft, adapter_version],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    stmt = select(ResponseCache).where(
        ResponseCache.category == "weather",
        ResponseCache.parameters_hash == key,
        ResponseCache.model_used == target,
    )
    cached = await db.scalar(stmt)
    if cached:
        result = json.loads(cached.output)
        if (
            result.get("review_id")
            and await db.scalar(
                select(WeatherReview.status).where(WeatherReview.id == key)
            )
            != "pending"
        ):
            result["review_id"] = None
        await db.execute(
            update(ResponseCache)
            .where(ResponseCache.id == cached.id)
            .values(hits=ResponseCache.hits + 1)
        )
        await db.commit()
        return {**result, "cached": True}

    question = f"Как будет выглядеть {label} при погоде «{weather.condition}»?"
    context: list[str] = []
    if mode not in {"baseline", "agents_only"}:
        context.extend(
            await db.scalars(
                select(GlossaryEntry.definition)
                .where(
                    GlossaryEntry.category == "weather",
                    GlossaryEntry.id.like(f"wmo-{weather.weather_code}-%")
                    | GlossaryEntry.term.icontains(weather.condition, autoescape=True),
                )
                .order_by(GlossaryEntry.id)
                .limit(2)
            )
        )
    if mode in {"tm", "tm_hybrid", "tm_hybrid_critic", "tm_hybrid_editor", "full"}:
        context.extend(
            await index.search(db, f"{label} {weather.condition}", mode != "tm")
        )
    if mode == "tm_lora":
        hits = await search_tm(db, f"{label} {weather.condition}", True)
        context.extend(row.answer for row, _ in hits)
    reference = (
        f"{label}. Ожидается {weather.condition}, {weather.temperature_2m:g} °C. "
        f"Вероятность осадков {weather.precipitation_probability}%, "
        f"облачность {weather.cloud_cover}%. "
        f"Ожидается {'дневное' if weather.is_day else 'ночное'} освещение."
    )
    text = draft if draft is not None else reference
    used = target
    if target != "rules" and draft is None:
        prompt = (
            "Кратко опиши ожидаемый вид улицы на русском. Факты прогноза обязательны; "
            "архивные примеры — только для описания. Не выдумывай данные. "
            f"{text}\nКонтекст: {context}"
        )
        for provider in (target, "huggingface"):
            try:
                state = await WeatherWriter(engine=provider).process({"prompt": prompt})
                text, used = state["answer"], provider
                break
            except Exception as exc:
                if (
                    strict
                    or provider == "huggingface"
                    or not settings.fallback_to_huggingface
                ):
                    raise EngineUnavailable(
                        "Выбранный текстовый движок недоступен"
                    ) from exc
    state = {
        "question": question,
        "answer": text,
        "sources": [f"Open-Meteo: {reference}", *context],
        "reasoning_log": [],
    }
    if mode in {"full", "agents_only", "tm_hybrid_critic", "tm_hybrid_editor"}:
        state.update(
            use_critic=mode != "tm_hybrid_editor", use_editor=mode != "tm_hybrid_critic"
        )
        state = await Supervisor(
            critic=WeatherRuleCritic(weather)
            if used == "rules"
            else Critic(engine=used),
            editor=WeatherRuleEditor(reference)
            if used == "rules"
            else Editor(engine=used),
        ).process(state)
    uncertain = state.get("validation_passed") is False or state.get(
        "critic_failed", False
    )
    score = state.get("critic_score")
    review_id = None
    if (
        uncertain or (score is not None and score < CRITIC_PASS_THRESHOLD)
    ) and os.getenv("ACTIVE_LEARNING_ENABLED", "true") == "true":
        review_id = await store_review(db, key, question, state["answer"])

    result = {
        "description": state["answer"],
        "engine_used": used,
        "mode": mode,
        "cached": False,
        "reasoning_log": state["reasoning_log"],
        "critic_score": score,
        "critic_suggestions": state.get("critic_suggestions", []),
        "review_id": review_id,
        "context": context,
    }
    insert = (
        sqlite_insert if db.bind and db.bind.dialect.name == "sqlite" else pg_insert
    )
    await db.execute(
        insert(ResponseCache)
        .values(
            category="weather",
            parameters_hash=key,
            model_used=used,
            input_text=label,
            output=json.dumps(result, ensure_ascii=False),
        )
        .on_conflict_do_nothing()
    )
    await db.commit()
    return result
