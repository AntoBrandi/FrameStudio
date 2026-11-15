"""stable-diffusion.cpp for real, on the CPU (plan step M3.8, nightly CI).

Installs the pinned CPU build from GitHub through the engine's installer,
downloads a tiny checkpoint (SDXS-512, GGUF Q8_0, 683 MB, OpenRAIL++) from
Hugging Face through the model downloader, and makes one 512x512 still in one
step on the CPU through the engine's model and job API.

    FRAMESTUDIO_REAL_SDCPP=1 uv run pytest tests/test_sdcpp_real.py -s

``FRAMESTUDIO_REAL_SDCPP_CACHE=<folder>`` keeps the checkpoint between runs.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest
from PIL import Image, ImageStat

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.engines.base import EngineRun
from framestudio.engines.sdcpp.engine import SdcppEngine
from framestudio.engines.sdcpp.plan import install_plan
from framestudio.jobs.base import JobContext
from framestudio.local_models.download import download, resolve_url

from .conftest import TOKEN

pytestmark = pytest.mark.skipif(
    os.environ.get("FRAMESTUDIO_REAL_SDCPP") != "1",
    reason="real stable-diffusion.cpp: set FRAMESTUDIO_REAL_SDCPP=1 (downloads about 710 MB)",
)
SDXS = {
    "repo": "concedo/sdxs-512-tinySDdistilled-GGUF",
    "revision": "3144d898d61492f8382ffcabec055733fc5b2a0e",
    "path": "sdxs-512-tinySDdistilled_Q8_0.gguf",
    "bytes": 682_847_200,
    "sha256": "409ab23582ee074c6b9d5395784fc0741b0599fb9d138686c69087c71678eb6a",
}


@pytest.mark.anyio
async def test_a_still_on_the_cpu(tmp_path: Path) -> None:
    config = Config(
        data_dir=tmp_path / "data",
        token=TOKEN,
        ui_dist=tmp_path / "ui",
        fake_hw="cpu-only",
        secrets="file",
    )
    services = create_app(config).state.services
    plan = install_plan(services.hardware.profile())
    if plan.build is None:
        pytest.skip(plan.note or "no build for this machine")
    messages: list[str | None] = []
    ctx = JobContext("real", {}, 1, services, lambda _j, _f, m: messages.append(m))

    # The engine, as Settings › Machine installs it.
    services.connections.allow_download("github")
    engine = SdcppEngine(services)
    began = time.monotonic()
    await engine.install(ctx)
    print(f"installed {engine.state().version} in {time.monotonic() - began:.1f} s")

    # The checkpoint, as the model library downloads files.
    target = services.paths.models / "checkpoints" / SDXS["path"]
    cache = os.environ.get("FRAMESTUDIO_REAL_SDCPP_CACHE")
    cached = Path(cache) / SDXS["path"] if cache else None
    if cached is not None and cached.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cached, target)
    else:
        services.connections.allow_download("huggingface")
        async with services.outbound.client("huggingface", timeout=60) as client:
            await download(
                client,
                resolve_url(SDXS["repo"], SDXS["revision"], SDXS["path"]),
                target,
                size=SDXS["bytes"],
                sha256=SDXS["sha256"],
            )
        if cached is not None:
            cached.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(target, cached)

    job = EngineRun(
        workflow={
            "load": {"recipe": "sdxs", "models": {"model": f"checkpoints/{SDXS['path']}"}},
            "request": {
                "prompt": "a lighthouse on a cliff at dusk, oil painting",
                "width": 512,
                "height": 512,
                "seed": 7,
                "sample_params": {"sample_steps": 1, "guidance": {"txt_cfg": 1.0}},
                "output_format": "png",
            },
        },
        model="sdxs/q8_0",
        output_prefix="real",
    )
    try:
        began = time.monotonic()
        result = await engine.run(job, ctx)
        print(f"first still in {time.monotonic() - began:.1f} s (loading included)")
        began = time.monotonic()
        again = await engine.run(job, ctx)
        print(f"second still in {time.monotonic() - began:.1f} s")
        assert again.reused_model is True
    finally:
        await engine.stop()
    [output] = result.outputs
    with Image.open(output.path) as picture:
        assert picture.size == (512, 512)
        spread = ImageStat.Stat(picture.convert("L")).stddev[0]
    assert spread > 10, "the still is flat: nothing was drawn"
