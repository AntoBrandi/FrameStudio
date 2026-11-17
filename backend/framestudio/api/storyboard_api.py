"""The storyboard over HTTP (plan step M6.5): scenes and shots, the shot list,
batch keyframes, approving and rejecting keyframes, animating approved shots."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from framestudio.api.deps import ServicesDep
from framestudio.api.shots_api import _ERRORS, NOT_FOUND
from framestudio.api.shots_api import _http as shot_error
from framestudio.cinema import keyframes as kf
from framestudio.cinema import storyboard as sb

router = APIRouter(prefix="/api", tags=["storyboard"])


def _http(exc: Exception) -> HTTPException:
    return shot_error(exc)


@router.get("/projects/{project_id}/storyboard", responses=NOT_FOUND)
async def get_storyboard(project_id: str, services: ServicesDep) -> sb.StoryboardOut:
    try:
        return await asyncio.to_thread(sb.storyboard, services, project_id)
    except _ERRORS as exc:
        raise _http(exc) from None


@router.put("/projects/{project_id}/storyboard", responses=NOT_FOUND)
async def write_storyboard(
    project_id: str, body: sb.ShotListWrite, services: ServicesDep
) -> sb.WriteResult:
    """Write a shot list (as the Director's write_shot_list tool does)."""
    try:
        return await asyncio.to_thread(sb.write_shot_list, services, project_id, body)
    except _ERRORS as exc:
        raise _http(exc) from None


@router.post("/projects/{project_id}/storyboard/order", responses=NOT_FOUND)
async def order_storyboard(
    project_id: str, body: sb.StoryboardOrder, services: ServicesDep
) -> sb.StoryboardOut:
    try:
        return await asyncio.to_thread(sb.reorder, services, project_id, body)
    except _ERRORS as exc:
        raise _http(exc) from None


@router.post("/projects/{project_id}/storyboard/keyframes/estimate", responses=NOT_FOUND)
async def estimate_storyboard_keyframes(
    project_id: str, body: sb.KeyframesRequest, services: ServicesDep
) -> sb.BatchEstimate:
    try:
        return await sb.estimate_keyframes(services, project_id, body)
    except _ERRORS as exc:
        raise _http(exc) from None


@router.post("/projects/{project_id}/storyboard/keyframes", responses=NOT_FOUND)
async def make_storyboard_keyframes(
    project_id: str, body: sb.KeyframesRequest, services: ServicesDep
) -> sb.BatchResult:
    """Keyframes for every planned shot (or the shots named)."""
    try:
        return await sb.make_keyframes(services, project_id, body)
    except _ERRORS as exc:
        raise _http(exc) from None


@router.post("/projects/{project_id}/storyboard/animate/estimate", responses=NOT_FOUND)
async def estimate_storyboard_animation(
    project_id: str, body: sb.ShotSelection, services: ServicesDep
) -> sb.BatchEstimate:
    try:
        return await sb.estimate_animation(services, project_id, body)
    except _ERRORS as exc:
        raise _http(exc) from None


@router.post("/projects/{project_id}/storyboard/animate", responses=NOT_FOUND)
async def animate_storyboard(
    project_id: str, body: sb.ShotSelection, services: ServicesDep
) -> sb.BatchResult:
    """A clip for every shot with an approved keyframe (or the shots named)."""
    try:
        return await sb.animate_shots(services, project_id, body)
    except _ERRORS as exc:
        raise _http(exc) from None


@router.post("/shots/{shot_id}/approve", tags=["shots"], responses=NOT_FOUND)
async def approve_shot_keyframe(
    shot_id: str, body: sb.Approve, services: ServicesDep
) -> kf.ShotOut:
    try:
        return await asyncio.to_thread(sb.approve_keyframe, services, shot_id, body)
    except _ERRORS as exc:
        raise _http(exc) from None


@router.post("/shots/{shot_id}/reject", tags=["shots"], responses=NOT_FOUND)
async def reject_shot_keyframe(shot_id: str, body: sb.Reject, services: ServicesDep) -> kf.ShotOut:
    try:
        return await asyncio.to_thread(sb.reject_keyframe, services, shot_id, body)
    except _ERRORS as exc:
        raise _http(exc) from None
