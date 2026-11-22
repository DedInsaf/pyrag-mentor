"""Run the project's three agents with fixed model replies for a free demo."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

from backend.agents.critic import Critic
from backend.agents.editor import Editor
from backend.agents.supervisor import Supervisor
from backend.agents.validator import Validator


def review(score, suggestions):
    return json.dumps({"overall_score": score, "suggestions": suggestions})


async def demonstrate(rollback):
    validator = Validator()
    critic = Critic(engine="yandexgpt")
    editor = Editor(engine="yandexgpt")
    initial = "Через два часа ожидается дождь." if rollback else "Дождь."
    edited = (
        "Осадков нет."
        if rollback
        else "Через два часа ожидается дождь. За час выпадет около 5 мм осадков."
    )
    state = {
        "question": "Как будет выглядеть улица через два часа?",
        "answer": initial,
        "sources": ["Учебный прогноз: дождь, 5 мм за час."],
    }
    with (
        patch.object(
            critic,
            "_call_llm",
            AsyncMock(
                side_effect=[
                    review(4, ["Уточнить время и количество осадков"]),
                    review(9, []),
                ]
            ),
        ),
        patch.object(editor, "_call_llm", AsyncMock(return_value=edited)),
    ):
        result = await Supervisor(
            validator=validator, critic=critic, editor=editor
        ).process(state)
    assert result["editor_rolled_back"] == rollback
    assert result["answer"] == (initial if rollback else edited)
    print(f"\n{'Откат' if rollback else 'Улучшение'}\nЧерновик: {initial}")
    print(f"Правка: {edited}\nИтог: {result['answer']}")
    for event in result["reasoning_log"]:
        print(json.dumps(event, ensure_ascii=False))


async def main():
    print("Демонстрация: ответы модели заданы заранее, внешних запросов нет.")
    await demonstrate(rollback=False)
    await demonstrate(rollback=True)


if __name__ == "__main__":
    asyncio.run(main())
