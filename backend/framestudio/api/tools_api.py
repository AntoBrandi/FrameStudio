"""The tool layer over HTTP (plan step M6.1): the same tools, schemas and
checks the Director uses. Calls here act for the signed-in user, so every
permission class is allowed; ``ask_user`` needs a Director session."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query

from framestudio.api.deps import ServicesDep
from framestudio.tools import SpendEstimate, ToolContext, ToolError, ToolInfo, registry
from framestudio.tools.base import HTTP_STATUS

router = APIRouter(prefix="/api", tags=["tools"])

ProjectParam = Annotated[str | None, Query(description="The project the call works in")]
Arguments = Annotated[dict[str, Any], Body(default_factory=dict)]
ERRORS: dict[int | str, dict[str, Any]] = {
    status: {"description": kind} for kind, status in HTTP_STATUS.items()
}


def _http(error: ToolError) -> HTTPException:
    return HTTPException(
        HTTP_STATUS[error.kind],
        {"code": error.kind, "message": error.message, "problems": error.problems},
    )


def _context(services: ServicesDep, project_id: str | None) -> ToolContext:
    from framestudio.db.models import Project

    if project_id is not None:
        with services.db.session() as session:
            project = session.get(Project, project_id)
            if project is None or project.deleted_at is not None:
                raise HTTPException(404, {"code": "not_found", "message": "Project not found."})
    return ToolContext(services, project_id=project_id, caller="rest")


@router.get("/tools")
def list_tools() -> list[ToolInfo]:
    """Every tool with its permission class and argument schema."""
    return registry().info()


@router.post("/tools/{name}", responses=ERRORS)
async def call_tool(
    name: str, services: ServicesDep, arguments: Arguments, project_id: ProjectParam = None
) -> dict[str, Any]:
    """Run one tool with these arguments; the result is the tool's output."""
    try:
        outcome = await registry().invoke(_context(services, project_id), name, arguments)
    except ToolError as exc:
        raise _http(exc) from None
    return outcome.result


@router.post("/tools/{name}/estimate", responses=ERRORS)
async def estimate_tool(
    name: str, services: ServicesDep, arguments: Arguments, project_id: ProjectParam = None
) -> SpendEstimate:
    """What the call would cost (spend tools), without running it."""
    try:
        return await registry().estimate(_context(services, project_id), name, arguments)
    except ToolError as exc:
        raise _http(exc) from None
