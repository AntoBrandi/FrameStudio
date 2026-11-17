"""Director evals (plan step M6.6).

Each task runs in a fresh, throw-away app on the mock engine, so the only
spending is the language model's: the project is set up, one message is sent,
questions are answered with their first option, spending is approved within
the session budget, and the outcome is checked automatically:

* every tool call named a real tool with valid arguments (tool validity);
* the tools a task expects were called, and the ones it forbids were not;
* every shot list the Director wrote passed the schema;
* the project shows the effect (an element with pictures, the shots, the
  brief, a folder, a fixed prompt, generations…);
* the session finished (not stuck, not failed).

``run_evals`` runs tasks against one model ("provider/model", or the offline
scripted model ``fake/demo``) within a US-dollar budget and returns results
that ``write_results`` saves and ``table`` prints. ``framestudio
director-evals`` is the command.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import secrets
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from framestudio.llm.base import LLMProvider

log = logging.getLogger("framestudio.evals")

TASKS = Path(__file__).with_name("evals.yaml")
RESULTS = Path(__file__).with_name("eval_results")
CHECKS = frozenset(
    {"reply_contains", "asked", "elements", "shots", "prompt_lacks", "brief_contains", "folder",
     "generations"}
)  # fmt: skip
#: Rounds of answering questions before a task counts as stuck.
MAX_ROUNDS = 6


class Picture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    colour: tuple[int, int, int] = (128, 128, 128)
    caption: str = ""


class ElementSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    category: str = "character"
    description: str = ""
    picture: str | None = None


class Setup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brief: str | None = None
    pictures: list[Picture] = []
    elements: list[ElementSetup] = []
    shot_list: dict[str, Any] | None = None
    keyframes: bool = False
    approve: bool = False


class EvalTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    title: str
    setup: Setup = Field(default_factory=Setup)
    attach: list[str] = []
    prompt: str
    expect: list[str] = []
    forbid: list[str] = []
    checks: list[dict[str, Any]] = []
    #: Where it came from: this file, or a skill's front-matter.
    source: str = "evals.yaml"


class Check(BaseModel):
    name: str
    passed: bool
    detail: str = ""


class TaskResult(BaseModel):
    id: str
    title: str
    source: str
    score: float
    passed: bool
    checks: list[Check]
    tool_calls: int
    valid_calls: int
    tools: list[str]
    status: str
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0


class EvalRun(BaseModel):
    model: str
    started_at: datetime
    tasks: list[TaskResult]
    score: float
    passed: int
    total: int
    tool_validity: float
    cost_usd: float
    #: Tasks not run because the budget ran out.
    skipped: list[str] = []


def load_tasks(path: Path = TASKS, with_skills: bool = True) -> list[EvalTask]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    tasks = [EvalTask.model_validate(item) for item in data["tasks"]]
    if with_skills:
        from framestudio.director.skills import load_skills
        from framestudio.tools import registry

        skills = load_skills(None, set(registry().names()))
        for skill in sorted(skills.skills.values(), key=lambda s: s.name):
            for index, check in enumerate(skill.evals):
                tasks.append(
                    EvalTask(
                        id=f"skill-{skill.name}-{index + 1}",
                        title=f"Skill: {skill.title}",
                        prompt=check.prompt,
                        expect=check.expect_tools,
                        forbid=check.forbid_tools,
                        source=f"skills/{skill.name}.md",
                    )
                )
    ids = [t.id for t in tasks]
    if len(set(ids)) != len(ids):
        raise ValueError("eval task ids must be unique")
    return tasks


# ---------------------------------------------------------------- running


def _png(colour: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (640, 480), colour).save(buffer, format="PNG")
    return buffer.getvalue()


async def _setup(services: Any, project_id: str, setup: Setup) -> dict[str, str]:
    """Build the task's starting point; returns picture name → asset id."""
    from framestudio.library import assets as lib
    from framestudio.library import elements as el
    from framestudio.library import projects as proj
    from framestudio.library.assets import Placement, ingest_file

    pictures: dict[str, str] = {}

    def build() -> None:
        if setup.brief:
            proj.patch_project(services, project_id, proj.ProjectPatch(brief=setup.brief))
        for picture in setup.pictures:
            path = services.media.temp_path(".png")
            path.write_bytes(_png(picture.colour))
            made, _ = ingest_file(
                services,
                path,
                name=f"{picture.name}.png",
                provenance="uploaded",
                placement=Placement(project_id=project_id),
            )
            pictures[picture.name] = made.id
            if picture.caption:
                lib.patch_asset(services, made.id, lib.AssetPatch(caption=picture.caption))
        for element in setup.elements:
            el.create_element(
                services,
                el.ElementCreate(
                    name=element.name,
                    category=element.category,  # type: ignore[arg-type]
                    description=element.description,
                    project_id=project_id,
                    asset_ids=[pictures[element.picture]] if element.picture else [],
                ),
            )

    await asyncio.to_thread(build)
    if setup.shot_list:
        from framestudio.cinema import storyboard as sb

        await asyncio.to_thread(
            sb.write_shot_list,
            services,
            project_id,
            sb.ShotListWrite.model_validate(setup.shot_list),
        )
    if setup.keyframes:
        await _keyframes(services, project_id, setup.approve)
    return pictures


async def _keyframes(services: Any, project_id: str, approve: bool) -> None:
    from framestudio.cinema import storyboard as sb

    await sb.make_keyframes(services, project_id, sb.KeyframesRequest(count=1))
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        board = await asyncio.to_thread(sb.storyboard, services, project_id)
        shots = [s for scene in board.scenes for s in scene.shots]
        if all(s.status == "choose" for s in shots):
            break
        await asyncio.sleep(0.05)
    if approve:
        for shot in shots:
            asset = shot.keyframes[0].asset
            if asset is not None:
                await asyncio.to_thread(
                    sb.approve_keyframe, services, shot.id, sb.Approve(asset_id=asset.id)
                )


async def _converse(services: Any, session_id: str, limit: float) -> Any:
    """Wait for the turn; answer questions with their first option and
    decline approvals left open (over budget), until the session rests."""
    from framestudio.director import store
    from framestudio.director.schemas import DirectorAnswers, DirectorApproval
    from framestudio.tools.story_tools import Answer

    deadline = time.monotonic() + limit
    for _ in range(MAX_ROUNDS):
        while services.director.running(session_id):
            if time.monotonic() > deadline:
                await services.director.cancel(session_id)
                break
            await services.director.idle(session_id)
        detail = await asyncio.to_thread(store.get, services, session_id)
        if detail.status != "waiting":
            return detail
        for message in detail.messages:
            for call in message.tool_calls:
                if call.status == "question":
                    answers = [
                        Answer(question=q["question"], choices=(q.get("options") or [])[:1])
                        for q in call.arguments.get("questions", [])
                    ]
                    await services.director.answer(
                        session_id, call.id, DirectorAnswers(answers=answers)
                    )
                elif call.status == "approval":
                    await services.director.approve(
                        session_id, call.id, DirectorApproval(approve=False, note="eval budget")
                    )
    return await asyncio.to_thread(store.get, services, session_id)


def _check(services: Any, project_id: str, detail: Any, check: dict[str, Any]) -> Check:
    from framestudio.cinema import storyboard as sb
    from framestudio.db.models import Folder, Generation
    from framestudio.library import elements as el
    from framestudio.library import projects as proj

    ((kind, spec),) = check.items()
    if kind not in CHECKS:
        raise ValueError(f"unknown check {kind!r}")
    replies = " ".join(
        p.text or ""
        for m in detail.messages
        if m.kind == "assistant"
        for p in m.parts
        if p.type == "text"
    )
    if kind == "reply_contains":
        missing = [w for w in spec if w.lower() not in replies.lower()]
        return Check(
            name=f"reply mentions {', '.join(spec)}", passed=not missing, detail=str(missing)
        )
    if kind == "asked":
        asked = any(c.name == "ask_user" for m in detail.messages for c in m.tool_calls)
        return Check(name="asked the user", passed=asked == bool(spec))
    if kind == "elements":
        found = [
            e
            for e in el.list_elements(services, project_id=project_id)
            if e.handle == spec["handle"] or e.handle.startswith(spec["handle"])
        ]
        pictures = max((len(e.media) for e in found), default=-1)
        ok = bool(found) and pictures >= spec.get("min_pictures", 0)
        return Check(name=f"element @{spec['handle']}", passed=ok, detail=f"pictures={pictures}")
    if kind == "shots":
        board = sb.storyboard(services, project_id)
        count = sum(len(s.shots) for s in board.scenes)
        ok = spec.get("min", 0) <= count <= spec.get("max", 10_000)
        return Check(name="shots in the storyboard", passed=ok, detail=f"{count} shots")
    if kind == "prompt_lacks":
        board = sb.storyboard(services, project_id)
        shots = [s for scene in board.scenes for s in scene.shots]
        index = spec["shot"] - 1
        prompt = shots[index].prompt if index < len(shots) else ""
        ok = bool(prompt) and spec["text"].lower() not in prompt.lower()
        return Check(name=f"shot {spec['shot']} fixed", passed=ok, detail=prompt[:120])
    if kind == "brief_contains":
        project = proj.get_project(services, project_id)
        brief = project.brief if project else ""
        missing = [w for w in spec if w.lower() not in brief.lower()]
        return Check(name="brief updated", passed=not missing, detail=str(missing))
    if kind == "folder":
        with services.db.session() as session:
            folder = (
                session.query(Folder).filter_by(project_id=project_id, name=spec["name"]).first()
            )
            folder_id = folder.id if folder else None
        count = -1
        if folder_id:
            found = [
                f
                for f in proj.list_folders(services, project_id, None, "manual")
                if f.id == folder_id
            ]
            count = found[0].asset_count if found else -1
        ok = spec.get("min_assets", 0) <= count <= spec.get("max_assets", 10_000)
        return Check(name=f"folder {spec['name']}", passed=ok, detail=f"{count} assets")
    if kind == "generations":
        with services.db.session() as session:
            count = session.query(Generation).filter_by(project_id=project_id).count()
        return Check(name="generations made", passed=count >= spec["min"], detail=f"{count}")
    raise ValueError(f"unknown check {kind!r}")


async def run_task(
    task: EvalTask,
    model: str,
    *,
    api_key: str | None = None,
    llm: LLMProvider | None = None,
    budget_usd: float = 0.5,
    limit_seconds: float = 240,
    root: Path | None = None,
) -> TaskResult:
    """One task in a fresh app. ``llm`` replaces the provider (tests, the
    offline model); otherwise ``api_key`` connects the model's provider."""
    from framestudio.app import create_app
    from framestudio.config import Config
    from framestudio.connections.service import ConnectionUpdate
    from framestudio.director import store
    from framestudio.director.schemas import DirectorMessageIn, DirectorSessionCreate
    from framestudio.library import projects as proj
    from framestudio.settings import AppSettingsPatch
    from framestudio.tools import registry

    provider = model.partition("/")[0]
    started = time.monotonic()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        config = Config(
            data_dir=Path(tmp) / "data",
            token=secrets.token_urlsafe(32),
            ui_dist=Path(tmp) / "ui",
            secrets="file",
            skip_setup=True,
        )
        app = create_app(config, llms={provider: llm} if llm is not None else None)
        services = app.state.services
        async with app.router.lifespan_context(app):
            if llm is None:
                await services.connections.update(
                    provider, ConnectionUpdate(api_key=SecretStr(api_key or ""), enabled=True)
                )
            services.settings.update(AppSettingsPatch(mock_latency_seconds=0.05))
            project = await asyncio.to_thread(
                proj.create_project, services, proj.ProjectCreate(name=task.title)
            )
            pictures = await _setup(services, project.id, task.setup)
            session = await asyncio.to_thread(
                store.create,
                services,
                DirectorSessionCreate(
                    project_id=project.id, model=model, budget_usd=budget_usd, auto_approve=True
                ),
            )
            await services.director.send(
                session.id,
                DirectorMessageIn(text=task.prompt, asset_ids=[pictures[n] for n in task.attach]),
            )
            detail = await _converse(services, session.id, limit_seconds)
            calls = [c for m in detail.messages for c in m.tool_calls]
            known = set(registry().names())
            invalid = [
                c
                for c in calls
                if c.name not in known
                or (c.error or "").startswith(
                    ("invalid: The arguments do not fit", "not_found: There is no tool")
                )
            ]
            names = [c.name for c in calls]
            checks = [Check(name=f"called {t}", passed=t in names) for t in task.expect] + [
                Check(name=f"did not call {t}", passed=t not in names) for t in task.forbid
            ]
            lists = [c for c in calls if c.name == "write_shot_list"]
            if lists:
                # Schema-valid: everything but arguments the tool refused.
                good = sum(1 for c in lists if c not in invalid)
                checks.append(
                    Check(
                        name="shot lists valid",
                        passed=good == len(lists),
                        detail=f"{good}/{len(lists)}",
                    )
                )
            checks.append(
                Check(
                    name="finished",
                    passed=detail.status == "idle",
                    detail=detail.error or detail.status,
                )
            )
            for item in task.checks:
                checks.append(await asyncio.to_thread(_check, services, project.id, detail, item))
            usage = detail.usage
    passed = sum(c.passed for c in checks)
    return TaskResult(
        id=task.id,
        title=task.title,
        source=task.source,
        score=round(passed / len(checks), 3) if checks else 0.0,
        passed=passed == len(checks),
        checks=checks,
        tool_calls=len(calls),
        valid_calls=len(calls) - len(invalid),
        tools=names,
        status=detail.status,
        error=detail.error,
        input_tokens=(usage.tokens.input_tokens or 0) + (usage.tokens.cache_read_tokens or 0),
        output_tokens=usage.tokens.output_tokens or 0,
        cost_usd=usage.llm_cost_usd,
        seconds=round(time.monotonic() - started, 1),
    )


async def run_evals(
    model: str,
    tasks: list[EvalTask],
    *,
    api_key: str | None = None,
    llm_factory: Callable[[], LLMProvider] | None = None,
    budget_usd: float = 2.0,
    per_task_usd: float = 0.5,
    progress: Callable[[TaskResult], None] | None = None,
) -> EvalRun:
    """Tasks one after another until the budget is spent."""
    results: list[TaskResult] = []
    skipped: list[str] = []
    spent = 0.0
    started = datetime.now(UTC)
    for task in tasks:
        if spent >= budget_usd:
            skipped.append(task.id)
            continue
        result = await run_task(
            task,
            model,
            api_key=api_key,
            llm=llm_factory() if llm_factory else None,
            budget_usd=min(per_task_usd, budget_usd - spent) + 1.0,
        )
        spent += result.cost_usd
        results.append(result)
        if progress:
            progress(result)
    calls = sum(r.tool_calls for r in results)
    valid = sum(r.valid_calls for r in results)
    return EvalRun(
        model=model,
        started_at=started,
        tasks=results,
        score=round(sum(r.score for r in results) / len(results), 3) if results else 0.0,
        passed=sum(r.passed for r in results),
        total=len(results),
        tool_validity=round(valid / calls, 3) if calls else 1.0,
        cost_usd=round(spent, 4),
        skipped=skipped,
    )


def write_results(run: EvalRun, folder: Path = RESULTS) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{run.model.replace('/', '__')}.json"
    path.write_text(json.dumps(run.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")
    return path


def load_results(folder: Path = RESULTS) -> list[EvalRun]:
    return [
        EvalRun.model_validate_json(p.read_text(encoding="utf-8"))
        for p in sorted(folder.glob("*.json"))
    ]


def table(runs: list[EvalRun]) -> str:
    """Models side by side: score, tasks passed, tool validity, cost."""
    lines = [
        "| Model | Score | Passed | Valid tool calls | Cost | Run |",
        "|---|---|---|---|---|---|",
    ]
    for run in sorted(runs, key=lambda r: -r.score):
        lines.append(
            f"| {run.model} | {run.score:.0%} | {run.passed}/{run.total} | "
            f"{run.tool_validity:.0%} | ${run.cost_usd:.2f} | {run.started_at:%Y-%m-%d} |"
        )
    return "\n".join(lines)
