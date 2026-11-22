"""Lazy HuggingFace text-generation adapter."""

from __future__ import annotations

import asyncio
import json
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

_generation_lock = threading.Lock()


def text_model_is_cached(model_name: str) -> bool:
    """Check the local text model snapshot without downloading or generating."""
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    path = Path(model_name)
    if not path.is_dir():
        try:
            path = Path(snapshot_download(model_name, local_files_only=True))
        except (LocalEntryNotFoundError, ValueError):
            return False
    if not (path / "config.json").is_file() or not any(
        (path / name).is_file() for name in ("tokenizer.json", "tokenizer.model")
    ):
        return False
    index = path / "model.safetensors.index.json"
    if not index.is_file():
        return (path / "model.safetensors").is_file()
    try:
        weights = json.loads(index.read_text())["weight_map"]
        return bool(weights) and all(
            (path / name).is_file() for name in weights.values()
        )
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return False


class HuggingFaceLLM:
    """Load a Transformers pipeline only when generation is first requested."""

    def __init__(self, model_name: str):
        self.model_name = model_name
        self._pipeline: Any = None

    def _get_pipeline(self) -> Any:
        if self._pipeline is None:
            from transformers import pipeline

            self._pipeline = pipeline("text-generation", model=self.model_name)
        return self._pipeline

    async def generate(
        self,
        prompt: str,
        *,
        max_new_tokens: int,
        temperature: float,
        seed: int,
    ) -> str:
        def run() -> str:
            import torch

            torch.manual_seed(seed)
            result = self._get_pipeline()(
                prompt,
                max_new_tokens=max_new_tokens,
                do_sample=temperature > 0,
                temperature=max(temperature, 0.01),
                return_full_text=False,
            )
            return str(result[0]["generated_text"]).strip()

        def locked_run() -> str:
            with _generation_lock:
                return run()

        return await asyncio.to_thread(locked_run)


@lru_cache(maxsize=1)
def get_hf_llm(model_name: str) -> HuggingFaceLLM:
    return HuggingFaceLLM(model_name)


def unload_hf_llm() -> None:
    get_hf_llm.cache_clear()
