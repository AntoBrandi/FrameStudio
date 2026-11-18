"""M6.7: the offline Director. llama.cpp's build and placement per machine,
its installer (pinned checksum, safe tar with library links), the engine on
its stand-in (one model at a time, reuse, the GPU lane only on GPU tiers),
the language-model adapter (chat format, streamed tool calls), the tool-call
check (at least 90% valid calls over 50 scripted turns) that decides which
models are offered, and the Director running on a local model."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx2
import pytest

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.director import toolcalls
from framestudio.engines.llamacpp.engine import LlamaEngine, installed_llms
from framestudio.engines.llamacpp.install import install_llamacpp, safe_untar
from framestudio.engines.llamacpp.plan import Build, InstallPlan, install_plan, server_args
from framestudio.hardware import simulated_profiles
from framestudio.jobs.base import JobContext, JobError
from framestudio.llm.base import ChatRequest, ImagePart, Message, ToolCall, ToolResult
from framestudio.llm.fake import FakeLLM, Turn
from framestudio.llm.local_api import LocalLLM, chat_messages
from framestudio.providers.base import ProviderError
from framestudio.services import Services
from framestudio.tools import registry

from .comfy_fixtures import mark_installed
from .conftest import TOKEN

PROFILES = simulated_profiles()
MODEL = "qwen3-vl-4b"
SCRIPT = (
    "EXT. DINER - NIGHT\nRain hammers the neon sign. Maya pushes through the door. "
    "Lou looks up from the counter."
)


def _ctx(services: Services) -> JobContext:
    return JobContext("job-1", {}, 1, services, lambda *_: None)


# ---------------------------------------------------------------- builds and placement


@pytest.mark.parametrize(
    ("profile", "placement", "backend"),
    [
        ("cpu-only", "cpu", "cpu"),
        ("laptop-rtx3060-6gb", "cpu", "cpu"),  # the GPU stays free for pictures
        ("desktop-rtx4060-8gb", "cpu", "cpu"),
        ("rtx3060-12gb", "gpu", "vulkan"),
        ("rtx4090-24gb", "gpu", "vulkan"),
        ("rx7900xtx-rocm-24gb", "gpu", "vulkan"),
        ("m1-8gb", "cpu", "metal"),
        ("m3-max-36gb", "gpu", "metal"),
        ("intel-mac-16gb", "cpu", None),
    ],
)
def test_each_machine_gets_a_build_and_a_place(
    profile: str, placement: str, backend: str | None
) -> None:
    plan = install_plan(PROFILES[profile])
    assert plan.placement == placement
    assert (plan.build.backend if plan.build else None) == backend
    if backend is None:
        assert plan.note and "no build" in plan.note


def test_server_arguments() -> None:
    model, mmproj = Path("/m/llm/q.gguf"), Path("/m/llm/mmproj.gguf")
    cpu = server_args(PROFILES["laptop-rtx3060-6gb"], "cpu", port=9, model=model, mmproj=mmproj,
                      alias=MODEL)  # fmt: skip
    assert cpu[:4] == ["--host", "127.0.0.1", "--port", "9"]
    assert "--jinja" in cpu and cpu[cpu.index("-ngl") + 1] == "0"
    assert "--no-mmproj-offload" in cpu and "-t" in cpu
    gpu = server_args(PROFILES["rtx4090-24gb"], "gpu", port=9, model=model, mmproj=None,
                      alias=MODEL)  # fmt: skip
    assert gpu[gpu.index("-ngl") + 1] == "99" and "--mmproj" not in gpu and "-t" not in gpu


# ---------------------------------------------------------------- the installer


def _tar(
    files: dict[str, bytes], links: dict[str, str] | None = None, top: str = "llama-b1"
) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size, info.mode = len(data), 0o755
            archive.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.type, info.linkname = tarfile.SYMTYPE, target
            archive.addfile(info)
    return buffer.getvalue()


def test_untar_keeps_library_links_and_refuses_escapes(tmp_path: Path) -> None:
    data = _tar(
        {"llama-server": b"#!/bin/sh\n", "libllama.so.1.0.0": b"lib"},
        {"libllama.so.1": "libllama.so.1.0.0", "libllama.so": "libllama.so.1"},
    )
    dest = tmp_path / "bin"
    assert safe_untar(data, dest) == 13
    assert (dest / "libllama.so").resolve().name == "libllama.so.1.0.0"
    assert (dest / "llama-server").stat().st_mode & 0o111
    for bad in (
        _tar({"x": b"1"}, {"evil": "/etc/passwd"}),
        _tar({"x": b"1"}, {"evil": "../../outside"}),
        _tar({"x": b"1"}, {"dangling": "missing.so"}),
        _tar({"../../escape": b"1"}),
    ):
        with pytest.raises(JobError, match="Refused"):
            safe_untar(bad, tmp_path / "other")
    hard = io.BytesIO()
    with tarfile.open(fileobj=hard, mode="w:gz") as archive:
        info = tarfile.TarInfo("top/hard")
        info.type, info.linkname = tarfile.LNKTYPE, "top/x"
        archive.addfile(info)
    with pytest.raises(JobError, match="Refused"):
        safe_untar(hard.getvalue(), tmp_path / "third")


@pytest.fixture
def github(tmp_path: Path) -> Iterator[tuple[Services, list[str], dict[str, bytes]]]:
    assets: dict[str, bytes] = {}
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        name = request.url.path.rsplit("/", 1)[-1]
        if request.url.host == "github.com":
            return httpx2.Response(
                302, headers={"location": f"https://release-assets.githubusercontent.com/x/{name}"}
            )
        return (
            httpx2.Response(200, content=assets[name]) if name in assets else httpx2.Response(404)
        )

    config = Config(data_dir=tmp_path / "data", token=TOKEN, ui_dist=tmp_path / "ui",
                    fake_hw="cpu-only")  # fmt: skip
    app = create_app(config, http_transport=httpx2.MockTransport(handler))
    services = app.state.services
    services.connections.allow_download("github")
    yield services, seen, assets
    services.db.dispose()


@pytest.mark.anyio
async def test_install_checks_the_pinned_checksum(
    github: tuple[Services, list[str], dict[str, bytes]],
) -> None:
    services, seen, assets = github
    engine = LlamaEngine(services)
    data = _tar({"llama-server": b"#!/bin/sh\n", "libllama.so.1": b"lib"})
    assets["llama-test.tar.gz"] = data

    def plan(digest: str) -> InstallPlan:
        build = Build("linux", "x86_64", "cpu", "llama-test.tar.gz", len(data), digest, len(data))
        return InstallPlan(build, "cpu", None)

    with pytest.raises(JobError, match="checksum"):
        await install_llamacpp(services, plan("0" * 64), engine.paths, _ctx(services))
    assert not engine.installed
    manifest = await install_llamacpp(
        services, plan(hashlib.sha256(data).hexdigest()), engine.paths, _ctx(services)
    )
    assert engine.installed and manifest["placement"] == "cpu"
    assert seen[-2].startswith("https://github.com/ggml-org/llama.cpp/releases/download/b12360/")


# ---------------------------------------------------------------- the engine and the adapter


@pytest.fixture
def services(tmp_path: Path) -> Iterator[Services]:
    config = Config(data_dir=tmp_path / "data", token=TOKEN, ui_dist=tmp_path / "ui",
                    fake_hw="laptop-rtx3060-6gb", fake_providers=True)  # fmt: skip
    app = create_app(config)
    yield app.state.services
    app.state.services.db.dispose()


def _install(services: Services, *variants: tuple[str, str]) -> LlamaEngine:
    engine = services.engines["llamacpp"]
    assert isinstance(engine, LlamaEngine)
    engine.paths.root.mkdir(parents=True, exist_ok=True)
    engine.paths.manifest.write_text(
        json.dumps({"engine": "llamacpp", "fake": True, "backend": "cpu", "placement": "cpu",
                    "installed_at": time.time(), "bytes": 0}),
        encoding="utf-8",
    )  # fmt: skip
    for model, variant in variants or ((MODEL, "test-tiny"),):
        mark_installed(services, model, variant)
    services.llm_registry.rebuild()
    return engine


@pytest.fixture
async def engine(services: Services) -> AsyncIterator[LlamaEngine]:
    engine = _install(services)
    try:
        yield engine
    finally:
        await engine.stop()


def test_installed_models_are_found_with_their_files(services: Services) -> None:
    _install(services, (MODEL, "gguf-q4_k_m"), ("gemma-4-e4b", "gguf-q4_k_m"))
    found = {c.model_id: c for c in installed_llms(services)}
    assert set(found) == {MODEL, "gemma-4-e4b"}
    assert found["gemma-4-e4b"].weights.name == "gemma-4-E4B-it-Q4_K_M.gguf"
    assert found["gemma-4-e4b"].mmproj is not None and "mmproj" in found["gemma-4-e4b"].mmproj.name


@pytest.mark.anyio
async def test_one_model_at_a_time_reused_between_requests(
    services: Services, engine: LlamaEngine
) -> None:
    _install(services, ("gemma-4-e4b", "gguf-q4_k_m"))
    first, second = {c.model_id: c for c in installed_llms(services)}.values()
    url = await engine.ensure(first)
    assert await engine.ensure(first) == url  # still loaded: no restart
    state = engine.state()
    assert state.status == "running" and state.loads == 1 and state.runs == 2
    await engine.ensure(second)
    assert engine.state().loads == 2 and engine.state().loaded == second.name
    # On a 6 GB laptop it runs on the CPU and leaves the GPU lane alone.
    assert services.gpu.holder is None
    await engine.release()
    assert engine.running  # nothing to free on the CPU


@pytest.mark.anyio
async def test_on_a_large_gpu_it_takes_the_lane_and_gives_it_back(tmp_path: Path) -> None:
    config = Config(data_dir=tmp_path / "data", token=TOKEN, ui_dist=tmp_path / "ui",
                    fake_hw="rtx4090-24gb", fake_providers=True)  # fmt: skip
    services = create_app(config).state.services
    engine = _install(services)
    try:
        await engine.ensure(installed_llms(services)[0])
        assert services.gpu.holder == "llamacpp" and "99" in engine.state().flags
        await services.gpu.claim("comfyui")  # an image job takes the GPU
        assert not engine.running
    finally:
        await engine.stop()
        services.db.dispose()


def test_the_chat_format() -> None:
    picture = ImagePart(b"\x89PNG", "image/png")
    request = ChatRequest(
        model=MODEL,
        system="Be the Director.",
        messages=(
            Message.user("Look", picture),
            Message.assistant("Looking.", ToolCall("c1", "view_image", {"asset_id": "a"})),
            Message("user", (ToolResult("c1", "a red door"), ToolResult("c2", "gone", True))),
        ),
    )
    out = chat_messages(request)
    assert out[0] == {"role": "system", "content": "Be the Director."}
    assert out[1]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert out[2]["tool_calls"][0]["function"] == {
        "name": "view_image",
        "arguments": '{"asset_id": "a"}',
    }
    assert out[3] == {"role": "tool", "tool_call_id": "c1", "content": "a red door"}
    assert out[4]["content"] == "Error: gone"


@pytest.mark.anyio
async def test_streamed_tool_calls_come_back_whole(services: Services, engine: LlamaEngine) -> None:
    llm = LocalLLM(services, engine)
    request = ChatRequest(
        model=MODEL,
        messages=(Message.user(toolcalls.CASES[38].prompt),),  # write a storyboard
        tools=registry().specs(),
    )
    with pytest.raises(ProviderError, match="tool-call check"):
        await llm.complete(request)  # not offered before it passes
    response = await llm.complete(request, unchecked=True)
    (call,) = response.tool_calls
    assert call.name == "write_shot_list" and call.id.startswith("call_")
    registry().parse(call.name, call.arguments)  # arrived in pieces, parses whole
    assert response.stop_reason == "tool_use" and response.usage.input_tokens > 0


# ---------------------------------------------------------------- the tool-call check


def test_the_check_covers_every_tool_twice() -> None:
    assert len(toolcalls.CASES) == 50
    counts: dict[str, int] = {}
    for case in toolcalls.CASES:
        counts[case.expect[0]] = counts.get(case.expect[0], 0) + 1
    assert set(counts) == set(registry().names()) and set(counts.values()) == {2}


@pytest.mark.anyio
async def test_the_check_scores_valid_and_right_calls() -> None:
    def good(case: toolcalls.Case) -> Turn:
        from framestudio.engines.llamacpp.fake_server import ANSWERS

        return Turn(tool_calls=(ToolCall("", case.expect[0], ANSWERS[case.expect[0]]),))

    script = [good(c) for c in toolcalls.CASES]
    script[0] = Turn("I would read the brief.")  # no call: invalid
    script[1] = Turn(tool_calls=(ToolCall("", "read_brief", {"verbose": True}),))  # bad args
    script[2] = Turn(tool_calls=(ToolCall("", "read_brief", {}),))  # valid, wrong tool
    script[3] = Turn(error=ProviderError("transient", "busy"))
    check = await toolcalls.run_check(FakeLLM(script=script, default=None), "fake-large")
    assert len(check.turns) == 50
    # The bad-arguments turn named the right tool; the valid wrong one did not.
    assert check.valid == pytest.approx(47 / 50) and check.right == pytest.approx(47 / 50)
    assert check.passed  # 94% >= 90%
    assert check.turns[1].problem and "verbose" in check.turns[1].problem
    sloppy = [Turn("No.")] * 6 + script[6:]
    assert not (await toolcalls.run_check(FakeLLM(script=sloppy, default=None), "m")).passed


@pytest.mark.anyio
async def test_only_models_that_pass_are_offered(
    services: Services, engine: LlamaEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from framestudio.llm.local_check import ToolCheckJob, local_models

    assert local_models(services).models[0].offered is False
    assert services.llm_registry.effective("director") is None
    # A model that answers a fifth of the check badly fails it and stays hidden.
    monkeypatch.setenv("FRAMESTUDIO_FAKE_LLAMA_SLOPPY", "0.2")
    await engine.stop()
    result = await ToolCheckJob().run(
        JobContext("j", {"model_id": MODEL}, 1, services, lambda *_: None)
    )
    assert result["passed"] is False and result["valid"] < 0.9
    assert local_models(services).models[0].check.passed is False  # type: ignore[union-attr]
    assert services.llm_registry.effective("director") is None
    monkeypatch.delenv("FRAMESTUDIO_FAKE_LLAMA_SLOPPY")
    await engine.stop()
    result = await ToolCheckJob().run(
        JobContext("j", {"model_id": MODEL}, 1, services, lambda *_: None)
    )
    assert result == {"model": f"local/{MODEL}", "valid": 1.0, "passed": True}
    out = local_models(services)
    assert out.models[0].offered and out.placement == "cpu"
    # Automatic picks it when nothing hosted is connected.
    assert services.llm_registry.effective("director") == f"local/{MODEL}"
    models = await services.llm_registry.models()
    assert [(p.provider, [m.ref for m in p.models]) for p in models] == [
        ("local", [f"local/{MODEL}"])
    ]


@pytest.mark.anyio
async def test_bundled_results_count(
    services: Services, engine: LlamaEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundled = tmp_path / "bundled"
    monkeypatch.setattr(toolcalls, "BUNDLED", bundled)
    check = toolcalls.ToolCheck(
        model=f"local/{MODEL}",
        checked_at="2026-11-17T00:00:00Z",  # type: ignore[arg-type]
        turns=[],
        valid=0.96,
        right=0.9,
        passed=True,
        seconds=1,
    )
    toolcalls.save(check, bundled)
    from framestudio.llm.local_check import local_models

    found = local_models(services).models[0]
    assert found.offered and found.check and found.check.source == "bundled"


# ---------------------------------------------------------------- the Director offline


@pytest.mark.anyio
async def test_the_director_runs_on_the_local_model(
    services: Services, engine: LlamaEngine
) -> None:
    from framestudio.director import store
    from framestudio.director.schemas import DirectorMessageIn, DirectorSessionCreate
    from framestudio.library import projects as proj

    toolcalls.save(
        toolcalls.ToolCheck(model=f"local/{MODEL}", checked_at="2026-11-17T00:00:00Z", turns=[],
                            valid=1, right=1, passed=True, seconds=1),
        services.paths.root / "director-checks",
    )  # fmt: skip
    await services.jobs.start()
    try:
        project = proj.create_project(services, proj.ProjectCreate(name="Offline"))
        session = store.create(services, DirectorSessionCreate(project_id=project.id))
        assert session.effective_model == f"local/{MODEL}"
        await services.director.send(session.id, DirectorMessageIn(text=SCRIPT))
        await services.director.idle(session.id)
        detail = store.get(services, session.id)
        calls = [c.name for m in detail.messages for c in m.tool_calls]
        assert detail.status == "waiting" and calls[:2] == ["read_brief", "list_elements"]
        assert "write_shot_list" in calls and calls[-1] == "ask_user"
        assert all(m.model == f"local/{MODEL}" for m in detail.messages if m.role == "assistant")
        assert detail.usage.llm_cost_usd == 0 and detail.usage.tokens.input_tokens
    finally:
        await services.director.stop()
        await services.jobs.stop()


@pytest.mark.anyio
async def test_setup_can_install_the_offline_director_pack(services: Services) -> None:
    from framestudio.api.setup_api import ENGINES_READY

    assert "llamacpp" in ENGINES_READY
    pack = next(p for p in services.local_catalog.packs.values() if "director" in p.covers)
    assert "later version" not in pack.description
    await asyncio.sleep(0)
