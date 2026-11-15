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

import json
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
from framestudio.net import loopback_client
from framestudio.services import Services

from .conftest import TOKEN

GOLDEN = Path(__file__).parent / "golden" / "comfy"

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


@pytest.fixture(scope="module")
def comfy_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One installation for the module (or FRAMESTUDIO_REAL_COMFY_DIR's)."""
    given = os.environ.get("FRAMESTUDIO_REAL_COMFY_DIR")
    return Path(given) if given else tmp_path_factory.mktemp("comfyui")


@pytest.fixture
async def real(tmp_path: Path, comfy_root: Path) -> AsyncIterator[tuple[Services, ComfyEngine]]:
    config = Config(
        data_dir=tmp_path / "data", token=TOKEN, ui_dist=tmp_path / "ui", fake_hw="cpu-only"
    )
    app = create_app(config)
    services: Services = app.state.services
    services.connections.allow_download("github")
    engine = ComfyEngine(services, root=comfy_root)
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


async def test_every_template_is_valid_for_the_pinned_comfyui(
    real: tuple[Services, ComfyEngine],
) -> None:
    """The golden workflows (tests/golden/comfy) pass ComfyUI's own checks:
    node types, input names and values, and model file names, with empty
    stand-ins for the files (ComfyUI validates a prompt before queueing it;
    the queued runs then fail at once on the empty files)."""
    services, engine = real
    if not engine.installed:
        await engine.install(_ctx(services))
    for file_id, entry in services.local_catalog.files.items():
        path = services.model_library.path(file_id)
        if entry.folder != "llm":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
    engine.paths.work("input").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48)).save(engine.paths.work("input") / "fs-job1-start.png")
    await engine.start()
    problems = {}
    async with loopback_client(engine._base, timeout=60) as client:
        broken = json.loads((GOLDEN / "z-image-turbo-gguf-q4_k_m.json").read_text("utf-8"))
        broken["7"]["inputs"]["sampler_name"] = "no-such-sampler"
        refused = await client.post("/prompt", json={"prompt": broken})
        assert refused.status_code == 400 and "7" in refused.json()["node_errors"]
        for golden in sorted(GOLDEN.glob("*.json")):
            workflow = json.loads(golden.read_text(encoding="utf-8"))
            response = await client.post("/prompt", json={"prompt": workflow})
            if response.status_code != 200:
                problems[golden.name] = response.json().get("node_errors") or response.text
            await client.post("/interrupt", json={})
        await client.post("/queue", json={"clear": True})
    assert not problems, json.dumps(problems, indent=1)[:4000]
