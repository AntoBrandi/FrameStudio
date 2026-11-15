"""M3.3 nightly: the real ComfyUI, installed and run on the CPU.

Skipped unless ``FRAMESTUDIO_REAL_COMFY=1``: it downloads ComfyUI from GitHub
and PyTorch's CPU build with ComfyUI's requirements (about 3 GB with uv's
cache). ``FRAMESTUDIO_REAL_COMFY_DIR`` keeps the installation between runs
(otherwise it goes in a temporary folder). The workflow needs no model
weights (an empty picture, saved), so it checks the installer, the
supervisor, the HTTP and WebSocket protocol and reading outputs against the
pinned ComfyUI; models are checked by the GPU smoke runs (M3.6).

    FRAMESTUDIO_REAL_COMFY=1 uv run pytest tests/test_engines_real.py -s
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from PIL import Image

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.engines.base import EngineRun
from framestudio.engines.comfyui.engine import ComfyEngine
from framestudio.jobs.base import JobContext
from framestudio.services import Services

from .conftest import TOKEN

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.environ.get("FRAMESTUDIO_REAL_COMFY") != "1",
        reason="real ComfyUI: set FRAMESTUDIO_REAL_COMFY=1 (downloads about 3 GB)",
    ),
]

#: Core nodes only: an empty 64×48 picture, saved like any output.
WORKFLOW = {
    "1": {
        "class_type": "EmptyImage",
        "inputs": {"width": 64, "height": 48, "batch_size": 1, "color": 0x3366AA},
    },
    "2": {
        "class_type": "SaveImage",
        "inputs": {"images": ["1", 0], "filename_prefix": "framestudio/nightly"},
    },
}


@pytest.fixture
async def real(tmp_path: Path) -> AsyncIterator[tuple[Services, ComfyEngine]]:
    config = Config(
        data_dir=tmp_path / "data", token=TOKEN, ui_dist=tmp_path / "ui", fake_hw="cpu-only"
    )
    app = create_app(config)
    services: Services = app.state.services
    services.connections.allow_download("github")
    root = Path(os.environ.get("FRAMESTUDIO_REAL_COMFY_DIR") or tmp_path / "comfyui")
    engine = ComfyEngine(services, root=root)
    try:
        yield services, engine
    finally:
        await engine.stop()
        await services.outbound.aclose()
        services.db.dispose()


def _ctx(services: Services) -> JobContext:
    def report(_job: str, fraction: float, message: str | None) -> None:
        print(f"  {fraction:4.0%} {message or ''}")

    return JobContext("nightly", {}, 1, services, report)


async def test_real_comfyui_installs_starts_and_runs_on_the_cpu(
    real: tuple[Services, ComfyEngine],
) -> None:
    services, engine = real
    if not engine.installed:
        await engine.install(_ctx(services))
    manifest = engine.manifest()
    assert manifest is not None and manifest["torch_key"] == "cpu"
    assert str(manifest["torch"]).endswith("+cpu")

    await engine.start()
    state = engine.state()
    assert state.status == "running", engine.tail
    assert state.flags == ["--cpu"]
    assert any("ComfyUI" in line or "comfy" in line.lower() for line in engine.tail)

    result = await engine.run(
        EngineRun(workflow=WORKFLOW, model="none", output_prefix="framestudio/nightly"),
        _ctx(services),
    )
    [output] = result.outputs
    with Image.open(output.path) as image:
        assert image.size == (64, 48)
    output.path.unlink()
    await engine.release()
    await engine.stop()
    assert engine.state().status == "installed"
