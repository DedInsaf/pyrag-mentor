import io
import subprocess
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from backend.data import local_image
from backend.data.weather import jpeg


def test_image_edit_uses_offline_model_and_returns_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_image, "ROOT", tmp_path)
    monkeypatch.setenv("HF_TOKEN", "test-token")
    model = tmp_path / ".weather-models" / "flux2-klein-4b-q4"
    executable = tmp_path / ".venv-weather/bin/mflux-generate-flux2-edit"
    executable.parent.mkdir(parents=True)
    executable.touch()
    for name in local_image.MODEL_FILES:
        weight = model / name
        weight.parent.mkdir(parents=True, exist_ok=True)
        weight.touch()

    photo = jpeg(Image.new("RGB", (80, 60), "#715039"))

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        env = kwargs["env"]
        assert env["HF_HUB_OFFLINE"] == "1"
        assert "HF_TOKEN" not in env
        assert command[command.index("--model") + 1] == str(model)
        source = Path(command[command.index("--image-paths") + 1])
        assert source.read_bytes() == photo
        output = Path(command[command.index("--output") + 1])
        Image.new("RGB", (80, 64), "#2780ae").save(output)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    result = local_image.edit_photo(photo, "Show wet asphalt and puddles.")
    with Image.open(io.BytesIO(result)) as image:
        assert image.size == (80, 64)
    assert result != photo
