"""The Director over HTTP (plan steps M6.2, M6.3): sessions, messages,
approvals and answers. Progress arrives as ``director.updated`` events, and
the reply as it is written as ``director.delta``."""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from framestudio.api.deps import ServicesDep
from framestudio.director import store
from framestudio.director.runtime import DirectorBusy
from framestudio.director.schemas import (
    DirectorAnswers,
    DirectorApproval,
    DirectorMessageIn,
    DirectorSessionCreate,
    DirectorSessionDetail,
    DirectorSessionOut,
    DirectorSessionPatch,
)
from framestudio.director.skills import SkillInput, SkillProblem

router = APIRouter(prefix="/api/director", tags=["director"])
ERRORS: dict[int | str, dict[str, str]] = {
    404: {"description": "Not found"},
    409: {"description": "Busy, or not waiting for this"},
}


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        what = str(exc).strip("'\"") or "item"
        return HTTPException(status.HTTP_404_NOT_FOUND, f"{what.capitalize()} not found")
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


@router.get("/sessions")
def list_director_sessions(
    services: ServicesDep,
    project_id: Annotated[str | None, Query(description="A project id, or 'none'")] = None,
    archived: bool = False,
) -> list[DirectorSessionOut]:
    return store.list_sessions(services, project_id, archived)


@router.post("/sessions", status_code=status.HTTP_201_CREATED, responses=ERRORS)
async def create_director_session(
    body: DirectorSessionCreate, services: ServicesDep
) -> DirectorSessionDetail:
    try:
        return await asyncio.to_thread(store.create, services, body)
    except LookupError as exc:
        raise _http(exc) from None


@router.get("/sessions/{session_id}", responses=ERRORS)
async def get_director_session(session_id: str, services: ServicesDep) -> DirectorSessionDetail:
    try:
        return await asyncio.to_thread(store.get, services, session_id)
    except LookupError as exc:
        raise _http(exc) from None


@router.patch("/sessions/{session_id}", responses=ERRORS)
async def patch_director_session(
    session_id: str, body: DirectorSessionPatch, services: ServicesDep
) -> DirectorSessionDetail:
    try:
        return await asyncio.to_thread(store.patch, services, session_id, body)
    except LookupError as exc:
        raise _http(exc) from None


@router.post("/sessions/{session_id}/messages", responses=ERRORS)
async def send_director_message(
    session_id: str, body: DirectorMessageIn, services: ServicesDep
) -> DirectorSessionDetail:
    """Write to the Director; it answers in the background."""
    try:
        return await services.director.send(session_id, body)
    except (LookupError, DirectorBusy) as exc:
        raise _http(exc) from None


@router.post("/sessions/{session_id}/cancel", responses=ERRORS)
async def cancel_director_session(session_id: str, services: ServicesDep) -> DirectorSessionDetail:
    try:
        return await services.director.cancel(session_id)
    except LookupError as exc:
        raise _http(exc) from None


@router.post("/sessions/{session_id}/retry", responses=ERRORS)
async def retry_director_session(session_id: str, services: ServicesDep) -> DirectorSessionDetail:
    try:
        return await services.director.retry(session_id)
    except (LookupError, DirectorBusy) as exc:
        raise _http(exc) from None


@router.post("/sessions/{session_id}/calls/{call_id}/approve", responses=ERRORS)
async def approve_director_call(
    session_id: str, call_id: str, body: DirectorApproval, services: ServicesDep
) -> DirectorSessionDetail:
    """Approve (or decline) a spend tool call the Director wants to make."""
    try:
        return await services.director.approve(session_id, call_id, body)
    except (LookupError, DirectorBusy) as exc:
        raise _http(exc) from None


@router.post("/sessions/{session_id}/calls/{call_id}/answer", responses=ERRORS)
async def answer_director_call(
    session_id: str, call_id: str, body: DirectorAnswers, services: ServicesDep
) -> DirectorSessionDetail:
    """Answer (or skip) the Director's questions."""
    try:
        return await services.director.answer(session_id, call_id, body)
    except (LookupError, DirectorBusy) as exc:
        raise _http(exc) from None


class SkillOut(BaseModel):
    name: str
    title: str
    description: str
    inputs: list[SkillInput]
    tools: list[str] | None
    source: Literal["bundled", "user"]
    body: str


class SkillsOut(BaseModel):
    #: Where the user's own skills go (Markdown files with front-matter).
    folder: str
    skills: list[SkillOut]
    #: Files that were left out, and why.
    problems: list[SkillProblem]


@router.get("/skills")
async def list_director_skills(services: ServicesDep) -> SkillsOut:
    """Bundled and user skills; ``/name`` in a message starts one (M6.4)."""

    def load() -> SkillsOut:
        services.paths.skills.mkdir(parents=True, exist_ok=True)
        found = services.director.skills()
        return SkillsOut(
            folder=str(services.paths.skills),
            skills=[
                SkillOut(**s.model_dump(include=set(SkillOut.model_fields)))
                for s in sorted(found.skills.values(), key=lambda s: s.name)
            ],
            problems=found.problems,
        )

    return await asyncio.to_thread(load)
