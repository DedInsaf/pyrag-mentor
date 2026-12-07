"""Train and apply a low-rank update to the frozen TM embedding projection."""

import asyncio
from pathlib import Path

import torch
from safetensors.torch import load_file, save_file
from sqlalchemy import ColumnElement, case, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from torch import Tensor, nn
from torch.nn import functional as F

from backend.db.models import KnowledgeBaseEntry
from backend.retrieval.weather_index import embed, tokens

ADAPTER = (
    Path(__file__).resolve().parents[2] / ".weather-models" / "tm-lora.safetensors"
)


class TMAdapter(nn.Module):
    """Learn B(A(x)) alongside the fixed identity projection on MiniLM vectors."""

    def __init__(self, dimension: int, rank: int = 8):
        super().__init__()
        self.down = nn.Linear(dimension, rank, bias=False)
        self.up = nn.Linear(rank, dimension, bias=False)
        nn.init.zeros_(self.up.weight)

    def forward(self, vectors: Tensor) -> Tensor:
        return F.normalize(vectors + self.up(self.down(vectors)), dim=-1)


def train(queries: Tensor, answers: Tensor, epochs: int) -> TMAdapter:
    """Match each archived question to its answer using in-batch negatives."""
    adapter = TMAdapter(queries.shape[1])
    optimizer = torch.optim.AdamW(adapter.parameters(), lr=0.003)
    for _ in range(epochs):
        permutation = torch.randperm(len(queries))
        for start in range(0, len(queries), 16):
            indices = permutation[start : start + 16]
            q, a = adapter(queries[indices]), adapter(answers[indices])
            scores = (q @ a.T) * 20
            loss = F.cross_entropy(scores, torch.arange(len(indices)))
            optimizer.zero_grad()
            torch.autograd.backward(loss)
            optimizer.step()
    return adapter.eval()


def save(adapter: TMAdapter, path: Path = ADAPTER) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    save_file(adapter.state_dict(), temporary)
    temporary.replace(path)


@torch.no_grad()
def similarity(vectors: list[list[float]], use_adapter: bool) -> list[float]:
    values = torch.tensor(vectors, dtype=torch.float32)
    if use_adapter:
        weights = load_file(ADAPTER)
        adapter = TMAdapter(values.shape[1])
        adapter.load_state_dict(weights)
        values = adapter(values)
    else:
        values = F.normalize(values, dim=-1)
    return (values[1:] @ values[0]).tolist()


async def search_tm(
    db: AsyncSession, query: str, use_adapter: bool
) -> list[tuple[KnowledgeBaseEntry, float]]:
    keywords = list(dict.fromkeys(tokens(query)))[:12]
    if not keywords:
        return []
    matches = [
        KnowledgeBaseEntry.content.icontains(word, autoescape=True) for word in keywords
    ]
    relevance: ColumnElement[int] = literal(0)
    for match in matches:
        relevance = relevance + case((match, 1), else_=0)
    entries = list(
        await db.scalars(
            select(KnowledgeBaseEntry)
            .where(KnowledgeBaseEntry.category == "weather", or_(*matches))
            .order_by(relevance.desc(), KnowledgeBaseEntry.id)
            .limit(32)
        )
    )
    if not entries:
        return []
    vectors = await asyncio.to_thread(embed, [query, *(row.answer for row in entries)])
    scores = await asyncio.to_thread(similarity, vectors, use_adapter)
    return sorted(zip(entries, scores, strict=True), key=lambda hit: -hit[1])[:5]
