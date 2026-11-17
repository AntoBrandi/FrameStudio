"""Storyboard tools (the shot list) and asking the user."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from framestudio.cinema.keyframes import ShotOut
from framestudio.cinema.storyboard import (
    Approve,
    BatchEstimate,
    BatchResult,
    KeyframesRequest,
    ShotListWrite,
    ShotSelection,
    StoryboardOut,
    animate_shots,
    approve_keyframe,
    estimate_animation,
    estimate_keyframes,
    make_keyframes,
    storyboard,
    write_shot_list,
)
from framestudio.cinema.storyboard import Started as BatchGeneration
from framestudio.tools.base import SpendEstimate, Tool, ToolContext, ToolError, to_thread


class ShotBrief(BaseModel):
    id: str
    title: str
    prompt: str
    notes: str
    duration: float | None
    status: str
    #: Keyframe pictures made so far (asset ids), and the approved one.
    keyframes: list[str]
    approved_keyframe: str | None
    #: Finished clips (asset ids).
    clips: list[str]


class SceneBrief(BaseModel):
    id: str
    title: str
    summary: str
    shots: list[ShotBrief]


class Storyboard(BaseModel):
    scenes: list[SceneBrief]
    #: Shots outside the scenes.
    unplaced: list[ShotBrief]
    warnings: list[str] = []


def _shot(shot: ShotOut) -> ShotBrief:
    return ShotBrief(
        id=shot.id,
        title=shot.title,
        prompt=shot.prompt,
        notes=shot.notes,
        duration=shot.duration,
        status=shot.status,
        keyframes=[g.asset.id for g in shot.keyframes if g.asset is not None],
        approved_keyframe=shot.keyframe_id,
        clips=[g.asset.id for g in shot.clips if g.asset is not None],
    )


def board(out: StoryboardOut, warnings: list[str] | None = None) -> Storyboard:
    return Storyboard(
        scenes=[
            SceneBrief(id=s.id, title=s.title, summary=s.summary, shots=[_shot(x) for x in s.shots])
            for s in out.scenes
        ],
        unplaced=[_shot(x) for x in out.unplaced],
        warnings=warnings or [],
    )


class ReadShotList(BaseModel):
    model_config = ConfigDict(extra="forbid")


async def read_shot_list(ctx: ToolContext, _args: ReadShotList) -> Storyboard:
    out = await to_thread(storyboard, ctx.services, ctx.require_project())
    return board(out)


async def write_shot_list_tool(ctx: ToolContext, args: ShotListWrite) -> Storyboard:
    result = await to_thread(write_shot_list, ctx.services, ctx.require_project(), args)
    return board(result.storyboard, result.warnings)


# ------------------------------------------------------------ ask_user


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=500)
    options: list[str] = Field(
        default_factory=list, max_length=6, description="Choices to offer (may be empty)."
    )
    multiple: bool = Field(default=False, description="Allow more than one choice.")
    free_text: bool = Field(default=True, description="Allow an answer in the user's words.")


class AskUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=120)
    questions: list[Question] = Field(min_length=1, max_length=5)


class Answer(BaseModel):
    question: str
    choices: list[str] = []
    text: str = ""
    skipped: bool = False


class Answers(BaseModel):
    answers: list[Answer]


async def ask_user(ctx: ToolContext, args: AskUser) -> Answers:
    assert ctx.ask is not None  # the registry refuses the call without a session
    reply = await ctx.ask(args)
    return Answers.model_validate(reply)


# ------------------------------------------------------------ keyframes and clips (M6.5)


class MakeKeyframes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_ids: list[str] = Field(
        default_factory=list,
        max_length=200,
        description="Shots to make keyframes for; empty for every planned shot.",
    )
    count: int = Field(default=1, ge=1, le=4, description="Keyframes per shot to choose from.")


class AnimateShots(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_ids: list[str] = Field(
        default_factory=list,
        max_length=200,
        description="Shots to animate; empty for every shot with an approved keyframe and no clip.",
    )


class ApproveKeyframe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_id: str
    asset_id: str = Field(description="One of the shot's keyframes (asset id).")


class BatchStarted(BaseModel):
    shot_ids: list[str]
    generations: list[BatchGeneration]
    problems: list[str]
    note: str


def _spend(estimate: BatchEstimate) -> SpendEstimate:
    return SpendEstimate(
        ok=estimate.ok,
        problems=estimate.problems,
        cost_usd=estimate.cost_usd,
        gpu_seconds=estimate.gpu_seconds or None,
        seconds=estimate.seconds,
        summary=estimate.summary,
        runtime="api" if estimate.cost_usd else ("local" if estimate.gpu_seconds else None),
    )


def _started(result: BatchResult, what: str) -> BatchStarted:
    return BatchStarted(
        shot_ids=result.shot_ids,
        generations=result.generations,
        problems=result.problems,
        note=f"{what} started for {len(result.shot_ids)} shot(s). get_job follows each job; "
        "read_shot_list shows them by shot.",
    )


async def make_keyframes_tool(ctx: ToolContext, args: MakeKeyframes) -> BatchStarted:
    body = KeyframesRequest(shot_ids=args.shot_ids, count=args.count)
    return _started(await make_keyframes(ctx.services, ctx.require_project(), body), "Keyframes")


async def estimate_keyframes_tool(ctx: ToolContext, args: MakeKeyframes) -> SpendEstimate:
    body = KeyframesRequest(shot_ids=args.shot_ids, count=args.count)
    return _spend(await estimate_keyframes(ctx.services, ctx.require_project(), body))


async def animate_shots_tool(ctx: ToolContext, args: AnimateShots) -> BatchStarted:
    body = ShotSelection(shot_ids=args.shot_ids)
    return _started(await animate_shots(ctx.services, ctx.require_project(), body), "Clips")


async def estimate_animation_tool(ctx: ToolContext, args: AnimateShots) -> SpendEstimate:
    body = ShotSelection(shot_ids=args.shot_ids)
    return _spend(await estimate_animation(ctx.services, ctx.require_project(), body))


async def approve_keyframe_tool(ctx: ToolContext, args: ApproveKeyframe) -> ShotBrief:
    project = ctx.require_project()

    def run() -> ShotBrief:
        with ctx.services.db.session() as session:
            from framestudio.db.models import Shot

            shot = session.get(Shot, args.shot_id)
            if shot is None or shot.project_id != project:
                raise ToolError("not_found", f"Shot {args.shot_id} not found here.")
        return _shot(approve_keyframe(ctx.services, args.shot_id, Approve(asset_id=args.asset_id)))

    return await to_thread(run)  # type: ignore[no-any-return]


# ------------------------------------------------------------ use_skill


class UseSkill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=48, description="A skill's name from the Skills list.")


class SkillGuide(BaseModel):
    name: str
    title: str
    #: Follow these until the task is done.
    instructions: str


async def use_skill(ctx: ToolContext, args: UseSkill) -> SkillGuide:
    from framestudio.director.skills import instructions

    skills = await to_thread(ctx.services.director.skills)
    skill = skills.get(args.name)
    if skill is None:
        known = ", ".join(sorted(skills.names())) or "none"
        raise ToolError("not_found", f"There is no skill {args.name!r}. Skills: {known}.")
    return SkillGuide(name=skill.name, title=skill.title, instructions=instructions(skill))


ShotListMode = Literal["replace", "append"]

TOOLS = [
    Tool(
        name="read_shot_list",
        description=(
            "The project's storyboard: scenes and their shots in order, with each shot's "
            "status, keyframes and clips."
        ),
        permission="read",
        input=ReadShotList,
        output=Storyboard,
        run=read_shot_list,
        needs_project=True,
    ),
    Tool(
        name="write_shot_list",
        description=(
            "Write the project's storyboard as scenes of planned shots (title, prompt with "
            "@elements and #moves, notes, duration, cinema controls). Planned shots get "
            "keyframes later; nothing is generated now."
        ),
        permission="write",
        input=ShotListWrite,
        output=Storyboard,
        run=write_shot_list_tool,
        needs_project=True,
    ),
    Tool(
        name="make_keyframes",
        description=(
            "Make keyframe pictures for planned shots of the storyboard (all planned shots "
            "when none are named). Costs money or GPU time; the user approves it first."
        ),
        permission="spend",
        input=MakeKeyframes,
        output=BatchStarted,
        run=make_keyframes_tool,
        estimate=estimate_keyframes_tool,
        needs_project=True,
    ),
    Tool(
        name="approve_keyframe",
        description="Approve one of a shot's keyframes; its clip will start from it.",
        permission="write",
        input=ApproveKeyframe,
        output=ShotBrief,
        run=approve_keyframe_tool,
        needs_project=True,
    ),
    Tool(
        name="animate_shots",
        description=(
            "Animate shots from their approved keyframes (every approved shot without a clip "
            "when none are named). Costs money or GPU time; the user approves it first."
        ),
        permission="spend",
        input=AnimateShots,
        output=BatchStarted,
        run=animate_shots_tool,
        estimate=estimate_animation_tool,
        needs_project=True,
    ),
    Tool(
        name="use_skill",
        description=(
            "Start following one of the skills listed in your instructions (by name); "
            "returns its steps."
        ),
        permission="read",
        input=UseSkill,
        output=SkillGuide,
        run=use_skill,
    ),
    Tool(
        name="ask_user",
        description=(
            "Ask the user one to five questions, with options and/or free text, and wait "
            "for the answers. Use it for decisions only they can make."
        ),
        permission="read",
        input=AskUser,
        output=Answers,
        run=ask_user,
        interactive=True,
    ),
]
