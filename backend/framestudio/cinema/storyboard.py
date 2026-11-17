"""The storyboard: a project's scenes and their shots in order (plan step M6.1,
shown and played in M6.5).

A shot list (written by the Director's ``write_shot_list`` tool, or sent
through the API) becomes scenes and *planned* shots: M5.7 shot records with a
prompt, cinema controls, models and notes, but no keyframes yet. Their
keyframes are made later, shot by shot or in a batch, through the same
functions as any other shot (``cinema.keyframes``).

Writing a list again replaces the storyboard: scenes are rebuilt, planned
shots that never got a keyframe are dropped, and shots that already have
pictures or clips are kept outside the scenes (``scene_id`` null) so no work
is lost.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session

from framestudio import prompts
from framestudio.catalog import ModelSpec, ParamError, validate_params
from framestudio.cinema import ShotSpec
from framestudio.cinema.keyframes import (
    Animate,
    MoreKeyframes,
    ShotCreate,
    ShotError,
    ShotOut,
    _models,
    animate,
    keyframe_params_for,
    more_keyframes,
    shot_out,
)
from framestudio.db.models import Asset, Generation, Project, Scene, Shot
from framestudio.generation import GenerationCreate, UnknownModelError, estimate_generations
from framestudio.services import Services

MAX_SCENES = 30
MAX_SHOTS = 40


class PlannedShot(BaseModel):
    """One shot of a shot list."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120, description="A few words naming the shot.")
    prompt: str = Field(
        min_length=1,
        max_length=4000,
        description=(
            "What the camera sees, as an image or video prompt. Name elements with "
            "@handle and camera moves with #move."
        ),
    )
    notes: str = Field(
        default="",
        max_length=2000,
        description="Action, dialogue and intent: what the shot is for.",
    )
    duration: float | None = Field(
        default=None, ge=1, le=30, description="Planned clip length in seconds."
    )
    spec: ShotSpec | None = Field(
        default=None,
        description="Cinema controls (film, camera, moves, palette, lighting) by vocabulary id.",
    )


class PlannedScene(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(
        default="", max_length=2000, description="Where and when, and what happens."
    )
    shots: list[PlannedShot] = Field(min_length=1, max_length=MAX_SHOTS)


class ShotList(BaseModel):
    """A storyboard as scenes of shots: the Director's structured output."""

    model_config = ConfigDict(extra="forbid")

    scenes: list[PlannedScene] = Field(min_length=1, max_length=MAX_SCENES)


class ShotListWrite(ShotList):
    mode: Literal["replace", "append"] = Field(
        default="replace",
        description=(
            "replace: the list becomes the storyboard (shots that already have pictures "
            "are kept aside); append: the scenes are added after the existing ones."
        ),
    )
    #: Models for the planned shots ("auto": the router's pick).
    keyframe_model: str = "auto"
    video_model: str = "auto"


class SceneOut(BaseModel):
    id: str
    position: int
    title: str
    summary: str
    shots: list[ShotOut]


class StoryboardOut(BaseModel):
    project_id: str
    scenes: list[SceneOut]
    #: Shots of the project outside every scene (made in the composer, or
    #: kept from an earlier list because they had pictures).
    unplaced: list[ShotOut]
    updated_at: datetime | None


class WriteResult(BaseModel):
    storyboard: StoryboardOut
    #: Problems that did not stop the write (unknown @handles, kept shots).
    warnings: list[str]


def _has_work(session: Session, shot_id: str) -> bool:
    return bool(session.scalar(select(exists().where(Generation.shot_id == shot_id))))


def storyboard(services: Services, project_id: str) -> StoryboardOut:
    with services.db.session() as session:
        if session.get(Project, project_id) is None:
            raise LookupError("project")
        scenes = session.scalars(
            select(Scene).where(Scene.project_id == project_id).order_by(Scene.position)
        ).all()
        shots = session.scalars(
            select(Shot)
            .where(Shot.project_id == project_id, Shot.archived.is_(False))
            .order_by(Shot.position, Shot.created_at)
        ).all()
        by_scene: dict[str | None, list[Shot]] = {}
        for shot in shots:
            by_scene.setdefault(shot.scene_id, []).append(shot)
        updated = session.scalar(
            select(func.max(Scene.updated_at)).where(Scene.project_id == project_id)
        )
        return StoryboardOut(
            project_id=project_id,
            scenes=[
                SceneOut(
                    id=scene.id,
                    position=scene.position,
                    title=scene.title,
                    summary=scene.summary,
                    shots=[shot_out(session, s) for s in by_scene.get(scene.id, [])],
                )
                for scene in scenes
            ],
            unplaced=[shot_out(session, s) for s in by_scene.get(None, [])],
            updated_at=updated,
        )


def write_shot_list(services: Services, project_id: str, body: ShotListWrite) -> WriteResult:
    """Turn a shot list into the project's storyboard (see the module notes)."""
    image, video = _models(
        services, ShotCreate(keyframe_model=body.keyframe_model, video_model=body.video_model)
    )  # UnknownModelError / ParamError when no model can do it
    warnings: list[str] = []
    with services.db.session() as session:
        if session.get(Project, project_id) is None:
            raise LookupError("project")
        vocabulary = prompts.load_vocabulary(session, project_id)
        start = 0
        if body.mode == "replace":
            old = session.scalars(select(Shot).where(Shot.project_id == project_id)).all()
            kept = 0
            for shot in old:
                if shot.scene_id is None:
                    continue
                if _has_work(session, shot.id):
                    shot.scene_id = None
                    kept += 1
                else:
                    session.delete(shot)
            if kept:
                warnings.append(
                    f"Kept {kept} shot{'s' if kept != 1 else ''} that already had pictures "
                    "outside the new scenes."
                )
            session.flush()
            session.execute(delete(Scene).where(Scene.project_id == project_id))
        else:
            start = 1 + (
                session.scalar(
                    select(func.max(Scene.position)).where(Scene.project_id == project_id)
                )
                or -1
            )
        for index, planned in enumerate(body.scenes):
            scene = Scene(
                project_id=project_id,
                position=start + index,
                title=planned.title.strip(),
                summary=planned.summary.strip(),
            )
            session.add(scene)
            session.flush()
            for position, item in enumerate(planned.shots):
                tokens = prompts.parse(item.prompt, vocabulary)
                for warning in prompts.warnings(tokens):
                    warnings.append(f"{item.title}: {warning}")
                video_params = (
                    clip_params(video, item.duration, {}, warnings, item.title)
                    if item.duration is not None
                    else validate_params(video, "video", {})
                )
                spec = item.spec if item.spec and not item.spec.is_empty() else None
                session.add(
                    Shot(
                        project_id=project_id,
                        scene_id=scene.id,
                        position=position,
                        title=item.title.strip(),
                        prompt=prompts.render(tokens),
                        prompt_tokens=[t.model_dump(mode="json") for t in tokens],
                        spec=spec.model_dump(mode="json", exclude_defaults=True) if spec else None,
                        notes=item.notes.strip(),
                        duration=item.duration,
                        video_model=video.id,
                        video_params=video_params,
                        keyframe_model=image.id,
                        keyframe_params=keyframe_params_for(image, video, video_params, {}),
                        checks={},
                    )
                )
    services.events.publish("storyboard.updated", {"project_id": project_id})
    return WriteResult(
        storyboard=storyboard(services, project_id), warnings=list(dict.fromkeys(warnings))
    )


def clip_params(
    video: ModelSpec,
    seconds: float,
    params: dict[str, Any],
    warnings: list[str] | None = None,
    title: str = "",
) -> dict[str, Any]:
    """The video model's settings with the planned length, clamped to what the
    model offers; its default length when a rule of the model refuses it."""
    wanted = dict(params)
    duration = video.params.get("duration")
    if duration is not None:
        low = duration.min if duration.min is not None else seconds
        high = duration.max if duration.max is not None else seconds
        wanted["duration"] = round(min(max(seconds, low), high))
    try:
        return validate_params(video, "video", wanted)
    except ParamError as exc:  # e.g. long clips only at low resolution
        if warnings is not None:
            warnings.append(f"{title}: {'; '.join(exc.problems)}; default length used")
        wanted.pop("duration", None)
        return validate_params(video, "video", wanted)


# ---------------------------------------------------------------- batches (M6.5)


class ShotSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Shots of this project; empty for every shot the action applies to.
    shot_ids: list[str] = Field(default_factory=list, max_length=200)


class KeyframesRequest(ShotSelection):
    #: Keyframes per shot, to choose from.
    count: int = Field(default=1, ge=1, le=4)


class BatchEstimate(BaseModel):
    ok: bool
    problems: list[str]
    #: The shots it would touch, in storyboard order.
    shot_ids: list[str]
    #: How many generations it starts.
    generations: int
    cost_usd: float | None
    #: Local GPU seconds, and wall time if run one after another.
    gpu_seconds: float | None
    seconds: float | None
    summary: str


class Started(BaseModel):
    id: str
    job_id: str | None
    shot_id: str


class BatchResult(BaseModel):
    shot_ids: list[str]
    generations: list[Started]
    #: Shots that could not start, and why.
    problems: list[str]


class Approve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: One of the shot's keyframes (its picture's asset id), or null to clear.
    asset_id: str | None


class Reject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: str


class SceneOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    shot_ids: list[str] = Field(default_factory=list, max_length=MAX_SHOTS * 4)


class StoryboardOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenes: list[SceneOrder] = Field(max_length=MAX_SCENES * 2)


def ordered_shots(services: Services, project_id: str) -> list[ShotOut]:
    board = storyboard(services, project_id)
    return [shot for scene in board.scenes for shot in scene.shots]


def _pick(
    services: Services, project_id: str, shot_ids: list[str], wanted: set[str]
) -> list[ShotOut]:
    shots = ordered_shots(services, project_id)
    if shot_ids:
        known = {s.id: s for s in shots}
        # Shots outside the scenes may be named explicitly.
        known.update({s.id: s for s in storyboard(services, project_id).unplaced})
        missing = [i for i in shot_ids if i not in known]
        if missing:
            raise LookupError("shot")
        return [known[i] for i in dict.fromkeys(shot_ids)]
    return [s for s in shots if s.status in wanted]


def _keyframe_request(shot: ShotOut, count: int) -> GenerationCreate:
    return GenerationCreate(
        mode="image",
        model=shot.keyframe_model,
        prompt=shot.prompt,
        prompt_tokens=shot.prompt_tokens or None,
        shot=shot.spec,
        batch=count,
        params=shot.keyframe_params,
        project_id=shot.project_id,
        folder_id=shot.folder_id,
    )


def _clip_request(shot: ShotOut) -> GenerationCreate:
    return GenerationCreate(
        mode="video",
        model=shot.video_model,
        prompt=shot.prompt,
        prompt_tokens=shot.prompt_tokens or None,
        shot=shot.spec,
        params=shot.video_params,
        start_frame=shot.keyframe_id,
        project_id=shot.project_id,
        folder_id=shot.folder_id,
    )


async def _estimate(
    services: Services, requests: list[tuple[ShotOut, GenerationCreate]], noun: str
) -> BatchEstimate:
    if not requests:
        return BatchEstimate(
            ok=False, problems=[f"No shots are ready for {noun}."], shot_ids=[], generations=0,
            cost_usd=None, gpu_seconds=None, seconds=None, summary="Nothing to do",
        )  # fmt: skip
    problems: list[str] = []
    cost = gpu = seconds = 0.0
    priced = timed = False
    for shot, request in requests:
        estimate = await estimate_generations(services, request, services.providers)
        problems += [f"{shot.title}: {p}" for p in estimate.problems]
        spec = services.catalog.get(estimate.model or request.model)
        if estimate.cost_usd is not None:
            cost += estimate.cost_usd
            priced = True
        if estimate.seconds is not None:
            timed = True
            seconds += estimate.seconds
            if spec is not None and spec.runtime == "local":
                gpu += estimate.seconds
    count = sum(r.batch for _, r in requests)
    shots = len(requests)
    return BatchEstimate(
        ok=not problems,
        problems=problems,
        shot_ids=[s.id for s, _ in requests],
        generations=count,
        cost_usd=round(cost, 4) if priced else None,
        gpu_seconds=round(gpu, 1) if timed and gpu else (0.0 if timed else None),
        seconds=round(seconds, 1) if timed else None,
        summary=f"{count} {noun} for {shots} shot{'s' if shots != 1 else ''}",
    )


async def estimate_keyframes(
    services: Services, project_id: str, body: KeyframesRequest
) -> BatchEstimate:
    shots = await asyncio.to_thread(_pick, services, project_id, body.shot_ids, {"planned"})
    return await _estimate(
        services,
        [(s, _keyframe_request(s, body.count)) for s in shots],
        "keyframe" + ("s" if len(shots) * body.count != 1 else ""),
    )


async def make_keyframes(
    services: Services, project_id: str, body: KeyframesRequest
) -> BatchResult:
    """Keyframes for planned shots (or the shots named), one batch per shot."""
    shots = await asyncio.to_thread(_pick, services, project_id, body.shot_ids, {"planned"})
    out = BatchResult(shot_ids=[], generations=[], problems=[])
    for shot in shots:
        try:
            made = await more_keyframes(
                services, shot.id, MoreKeyframes(count=body.count), services.providers
            )
        except (ParamError, UnknownModelError) as exc:
            problems = exc.problems if isinstance(exc, ParamError) else [str(exc)]
            out.problems += [f"{shot.title}: {p}" for p in problems]
            continue
        out.shot_ids.append(shot.id)
        before = {g.id for g in shot.keyframes}
        out.generations += [
            Started(id=g.id, job_id=g.job_id, shot_id=shot.id)
            for g in made.keyframes
            if g.id not in before
        ]
    services.events.publish("storyboard.updated", {"project_id": project_id})
    return out


async def estimate_animation(
    services: Services, project_id: str, body: ShotSelection
) -> BatchEstimate:
    shots = await asyncio.to_thread(_pick, services, project_id, body.shot_ids, {"approved"})
    ready = [s for s in shots if s.keyframe_id]
    estimate = await _estimate(
        services, [(s, _clip_request(s)) for s in ready], "clip" + ("s" if len(ready) != 1 else "")
    )
    missing = [f"{s.title}: approve a keyframe first" for s in shots if not s.keyframe_id]
    if missing:
        # The shots asked for that cannot start say why, before anything else.
        estimate.problems = missing + (estimate.problems if ready else [])
        estimate.ok = False
    return estimate


async def animate_shots(services: Services, project_id: str, body: ShotSelection) -> BatchResult:
    """A clip from each approved keyframe (shots approved and not animated
    yet, or the shots named)."""
    shots = await asyncio.to_thread(_pick, services, project_id, body.shot_ids, {"approved"})
    out = BatchResult(shot_ids=[], generations=[], problems=[])
    for shot in shots:
        if not shot.keyframe_id:
            out.problems.append(f"{shot.title}: approve a keyframe first")
            continue
        try:
            made = await animate(
                services, shot.id, Animate(keyframe_id=shot.keyframe_id), services.providers
            )
        except (ParamError, UnknownModelError) as exc:
            problems = exc.problems if isinstance(exc, ParamError) else [str(exc)]
            out.problems += [f"{shot.title}: {p}" for p in problems]
            continue
        out.shot_ids.append(shot.id)
        before = {g.id for g in shot.clips}
        out.generations += [
            Started(id=c.id, job_id=c.job_id, shot_id=shot.id)
            for c in made.clips
            if c.id not in before
        ]
    services.events.publish("storyboard.updated", {"project_id": project_id})
    return out


def _keyframe_assets(session: Session, shot_id: str) -> set[str]:
    return set(
        session.scalars(
            select(Asset.id)
            .join(Generation, Generation.id == Asset.source_generation_id)
            .where(Generation.shot_id == shot_id, Generation.shot_role == "keyframe")
        ).all()
    )


def approve_keyframe(services: Services, shot_id: str, body: Approve) -> ShotOut:
    """Approve one of the shot's keyframes (the clip will start from it)."""
    with services.db.session() as session:
        shot = session.get(Shot, shot_id)
        if shot is None:
            raise LookupError("shot")
        if body.asset_id is not None:
            if body.asset_id not in _keyframe_assets(session, shot_id):
                raise ShotError("Approve one of this shot's keyframes")
            asset = session.get(Asset, body.asset_id)
            if asset is None or asset.deleted_at is not None:
                raise ShotError("That keyframe is in the trash")
        shot.keyframe_id = body.asset_id
        session.flush()
        out = shot_out(session, shot)
    services.events.publish("shot.updated", {"id": shot_id})
    return out


def reject_keyframe(services: Services, shot_id: str, body: Reject) -> ShotOut:
    """Reject a keyframe: its picture goes to the trash (restorable)."""
    from framestudio.library.assets import trash_assets

    with services.db.session() as session:
        shot = session.get(Shot, shot_id)
        if shot is None:
            raise LookupError("shot")
        if body.asset_id not in _keyframe_assets(session, shot_id):
            raise ShotError("Reject one of this shot's keyframes")
        if shot.keyframe_id == body.asset_id:
            shot.keyframe_id = None
    trash_assets(services, [body.asset_id])
    with services.db.session() as session:
        shot = session.get(Shot, shot_id)
        assert shot is not None
        out = shot_out(session, shot)
    services.events.publish("shot.updated", {"id": shot_id})
    return out


def reorder(services: Services, project_id: str, body: StoryboardOrder) -> StoryboardOut:
    """Scenes in this order, each with these shots in order (shots may move
    between scenes; scenes and shots left out keep their place after)."""
    with services.db.session() as session:
        scenes = {
            s.id: s for s in session.scalars(select(Scene).where(Scene.project_id == project_id))
        }
        shots = {
            s.id: s for s in session.scalars(select(Shot).where(Shot.project_id == project_id))
        }
        for item in body.scenes:
            if item.id not in scenes or any(i not in shots for i in item.shot_ids):
                raise LookupError("scene or shot")
        named = [i.id for i in body.scenes]
        rest = sorted((s for s in scenes.values() if s.id not in named), key=lambda s: s.position)
        for position, scene_id in enumerate([*named, *(s.id for s in rest)]):
            scenes[scene_id].position = position
        for item in body.scenes:
            for position, shot_id in enumerate(item.shot_ids):
                shots[shot_id].scene_id = item.id
                shots[shot_id].position = position
    services.events.publish("storyboard.updated", {"project_id": project_id})
    return storyboard(services, project_id)
