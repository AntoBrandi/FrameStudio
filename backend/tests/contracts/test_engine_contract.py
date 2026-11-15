"""The engine contract (plan step M3.8): what every local engine behind the
M3.3 interface must do, run against each one — the mock engine, ComfyUI and
stable-diffusion.cpp (their stand-ins, decision D8):

- report its state, be installed, start and answer health checks;
- run a job with progress ("Step n of N") and return a picture;
- keep its model loaded for the next job with the same model, and say so;
- stop a job promptly when it is cancelled, and stay usable after;
- release its model when another consumer takes the GPU;
- stop.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.engines.base import Engine, EngineRun
from framestudio.engines.comfyui.provider import ComfyProvider
from framestudio.engines.mock import MockEngine
from framestudio.engines.sdcpp.provider import SdcppProvider
from framestudio.jobs.base import JobContext
from framestudio.providers.base import GenerationRequest
from framestudio.services import Services

from ..comfy_fixtures import fake_engine, fake_sdcpp, mark_installed
from ..conftest import TOKEN


def _request(steps: int) -> GenerationRequest:
    return GenerationRequest(
        mode="image",
        prompt="a lighthouse at dusk",
        seed=3,
        model="z-image-turbo",
        params={"aspect": "1:1", "steps": steps},
    )


@dataclass
class Subject:
    engine: Engine
    #: A job of ``steps`` sampler steps for this engine.
    job: Callable[[int], EngineRun]
    #: The engine stops between jobs (the mock is always running).
    supervised: bool = True


def _mock(_services: Services) -> Subject:
    engine = MockEngine()

    def job(steps: int) -> EngineRun:
        workflow = {"prompt": "a lighthouse", "seed": 3, "mode": "image", "steps": steps,
                    "step_seconds": 0.2}  # fmt: skip
        return EngineRun(workflow=workflow, model="mock/default", output_prefix="p")

    return Subject(engine, job, supervised=False)


def _comfyui(services: Services) -> Subject:
    engine = fake_engine(services)
    provider = ComfyProvider(services, engine)
    spec = services.catalog.get("z-image-turbo")
    assert spec is not None
    return Subject(engine, lambda steps: provider.build(spec, "gguf-q4_k_m", _request(steps), "p"))


def _sdcpp(services: Services) -> Subject:
    engine = fake_sdcpp(services)
    provider = SdcppProvider(services, engine)
    spec = services.catalog.get("z-image-turbo")
    assert spec is not None
    return Subject(engine, lambda steps: provider.build(spec, "gguf-q4_k_m", _request(steps), "p"))


ENGINES = {"mock": _mock, "comfyui": _comfyui, "sdcpp": _sdcpp}


@pytest.fixture
def services(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Services]:
    for name in ("FRAMESTUDIO_FAKE_COMFY_STEP_SECONDS", "FRAMESTUDIO_FAKE_SDCPP_STEP_SECONDS"):
        monkeypatch.setenv(name, "0.2")
    config = Config(
        data_dir=tmp_path / "data",
        token=TOKEN,
        ui_dist=tmp_path / "ui",
        fake_hw="desktop-rtx4060-8gb",
        hw_reports=tmp_path / "none",
    )
    app = create_app(config)
    mark_installed(app.state.services, "z-image-turbo", "gguf-q4_k_m")
    yield app.state.services
    app.state.services.db.dispose()


@pytest.fixture(params=list(ENGINES))
async def subject(request: pytest.FixtureRequest, services: Services) -> AsyncIterator[Subject]:
    made = ENGINES[request.param](services)
    try:
        yield made
    finally:
        await made.engine.stop()


def _ctx(services: Services, messages: list[Any]) -> JobContext:
    return JobContext("job", {}, 1, services, lambda _j, _f, m: messages.append(m))


@pytest.mark.anyio
async def test_life_cycle(subject: Subject, services: Services) -> None:
    engine = subject.engine
    assert isinstance(engine, Engine)
    state = engine.state()
    assert state.id == engine.id and state.name
    if subject.supervised:
        assert state.status == "installed" and not await engine.health()
    await engine.start()
    assert await engine.health()
    assert engine.state().status == "running"
    await engine.stop()
    if subject.supervised:
        assert not await engine.health() and engine.state().status == "installed"


@pytest.mark.anyio
async def test_a_job_reports_progress_and_reuses_its_model(
    subject: Subject, services: Services
) -> None:
    engine = subject.engine
    messages: list[Any] = []
    first = await engine.run(subject.job(4), _ctx(services, messages))
    [output] = first.outputs
    assert output.kind == "image" and output.path.is_file() and output.path.stat().st_size
    assert any(
        isinstance(m, str) and m.startswith("Step ") and m.endswith(" of 4") for m in messages
    )
    assert first.reused_model is False
    second = await engine.run(subject.job(2), _ctx(services, []))
    assert second.reused_model is True
    assert engine.state().loaded


@pytest.mark.anyio
async def test_cancel_stops_the_job_and_the_engine_stays_usable(
    subject: Subject, services: Services
) -> None:
    engine = subject.engine
    await engine.run(subject.job(2), _ctx(services, []))  # started and loaded
    task = asyncio.create_task(engine.run(subject.job(40), _ctx(services, [])))  # ~8 s
    await asyncio.sleep(1.0)
    started = asyncio.get_running_loop().time()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert asyncio.get_running_loop().time() - started < 3
    assert await engine.health()
    after = await engine.run(subject.job(2), _ctx(services, []))
    assert len(after.outputs) == 1


@pytest.mark.anyio
async def test_release_unloads_the_model(subject: Subject, services: Services) -> None:
    engine = subject.engine
    await engine.run(subject.job(2), _ctx(services, []))
    assert engine.state().loaded
    await engine.release()
    assert engine.state().loaded is None
    again = await engine.run(subject.job(2), _ctx(services, []))
    assert again.reused_model is False
