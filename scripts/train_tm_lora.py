"""Train a local LoRA adapter on archived weather question/answer pairs."""

import argparse
import asyncio
import random

import torch
from sqlalchemy import select

from backend.db.models import KnowledgeBaseEntry
from backend.db.session import AsyncSessionLocal, async_engine
from backend.retrieval.tm_lora import ADAPTER, save, train
from backend.retrieval.weather_index import embed


async def sample(limit: int) -> list[tuple[str, str]]:
    try:
        async with AsyncSessionLocal() as session:
            rows = await session.execute(
                select(KnowledgeBaseEntry.question, KnowledgeBaseEntry.answer)
                .where(KnowledgeBaseEntry.category == "weather")
                .order_by(KnowledgeBaseEntry.id)
            )
            by_answer = {answer: question for question, answer in rows}
    finally:
        await async_engine.dispose()
    pairs = [(question, answer) for answer, question in by_answer.items()]
    return random.Random(42).sample(pairs, min(limit, len(pairs)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=128)
    parser.add_argument("--epochs", type=int, default=5)
    args = parser.parse_args()
    if args.limit < 8 or args.epochs < 1:
        parser.error("Нужны как минимум 8 записей и одна эпоха.")
    pairs = asyncio.run(sample(args.limit))
    if len(pairs) < 8:
        parser.error("В TM мало записей. Сначала импортируйте погодный архив.")
    torch.manual_seed(42)
    questions, answers = zip(*pairs, strict=True)
    q, a = (
        torch.tensor(embed(list(group)), dtype=torch.float32)
        for group in (questions, answers)
    )
    holdout = max(2, len(q) // 5)
    adapter = train(q[:-holdout], a[:-holdout], args.epochs)
    save(adapter)
    with torch.no_grad():
        targets = torch.arange(holdout)
        base = (q[-holdout:] @ a[-holdout:].T).argmax(1)
        adapted = (adapter(q[-holdout:]) @ adapter(a[-holdout:]).T).argmax(1)
    print(f"В обучении: {len(q) - holdout}; в проверке: {holdout}.")
    print(
        f"Точное первое совпадение: {int((base == targets).sum())}/{holdout} "
        f"→ {int((adapted == targets).sum())}/{holdout}."
    )
    print(f"Адаптер сохранён: {ADAPTER}")


if __name__ == "__main__":
    main()
