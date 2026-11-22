"""Offline image-to-image editing through the isolated MFLUX executable."""

import io
import logging
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from PIL import Image

from backend.data.weather import ImageGenerationUnavailable, clean_photo

ROOT = Path(__file__).resolve().parents[2]
MODEL_FILES = (
    "tokenizer/tokenizer.json",
    "text_encoder/0.safetensors",
    "text_encoder/1.safetensors",
    "transformer/0.safetensors",
    "transformer/1.safetensors",
    "vae/0.safetensors",
)
_GPU = Lock()
logger = logging.getLogger(__name__)


def edit_photo(photo: bytes, prompt: str) -> bytes:
    executable = ROOT / ".venv-weather" / "bin" / "mflux-generate-flux2-edit"
    model = ROOT / ".weather-models" / "flux2-klein-4b-q4"
    if not executable.is_file() or not all(
        (model / file).is_file() for file in MODEL_FILES
    ):
        raise ImageGenerationUnavailable(
            "Локальная модель ещё не установлена. Инструкция есть в README проекта."
        )
    if not _GPU.acquire(blocking=False):
        raise ImageGenerationUnavailable(
            "На Mac уже генерируется кадр. Дождитесь результата и попробуйте ещё раз."
        )

    try:
        with TemporaryDirectory(prefix="weather-edit-") as work:
            source = Path(work) / "source.jpg"
            output = Path(work) / "edited.png"
            source.write_bytes(photo)
            with Image.open(io.BytesIO(photo)) as image:
                width, height = image.size
            scale = min(1, 768 / max(width, height))
            width, height = (
                max(64, round(dimension * scale / 16) * 16)
                for dimension in (width, height)
            )
            env = dict(os.environ)
            env.pop("HF_TOKEN", None)
            env.pop("HUGGING_FACE_HUB_TOKEN", None)
            env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
            completed = subprocess.run(
                [
                    str(executable),
                    "--model",
                    str(model),
                    "--base-model",
                    "flux2-klein-4b",
                    "--image-paths",
                    str(source),
                    "--prompt",
                    prompt,
                    "--steps",
                    "4",
                    "--seed",
                    "42",
                    "--width",
                    str(width),
                    "--height",
                    str(height),
                    "--output",
                    str(output),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            if completed.returncode or not output.is_file():
                logger.warning("Local MFLUX failed, exit code=%d", completed.returncode)
                raise ImageGenerationUnavailable(
                    "Локальная модель не смогла создать кадр. "
                    "Проверьте установку MFLUX."
                )
            return clean_photo(output.read_bytes())
    except subprocess.TimeoutExpired as exc:
        raise ImageGenerationUnavailable(
            "Генерация заняла больше пяти минут. Попробуйте ещё раз."
        ) from exc
    finally:
        _GPU.release()
