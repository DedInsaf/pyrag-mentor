"""Evaluate the eight text-pipeline modes against held-out archive facts."""

import argparse
import asyncio
import json
from pathlib import Path

from backend.db.session import AsyncSessionLocal, async_engine
from backend.services.weather_eval import evaluate


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument(
        "--engine", choices=["rules", "yandexgpt", "huggingface"], default="rules"
    )
    args = parser.parse_args()
    rows = json.loads(args.dataset.read_text())[: args.limit]
    if not rows:
        parser.error("Нужна хотя бы одна запись")
    try:
        async with AsyncSessionLocal() as db:
            report = await evaluate(db, rows, args.engine)
        print(
            json.dumps(
                {key: score.model_dump() for key, score in report.items()},
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        await async_engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
