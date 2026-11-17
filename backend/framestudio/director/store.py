"""Director sessions in the database: reading them out, adding messages and
tool calls, and turning stored messages back into LLM messages."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from framestudio.db.base import utcnow
from framestudio.db.models import Asset, DirectorMessage, DirectorSession, DirectorToolCall, Project
from framestudio.director.schemas import (
    OPEN,
    WAITING,
    DirectorCallOut,
    DirectorMessageOut,
    DirectorPart,
    DirectorSessionCreate,
    DirectorSessionDetail,
    DirectorSessionOut,
    DirectorSessionPatch,
    DirectorTokens,
    DirectorUsage,
)
from framestudio.llm.base import (
    Message,
    Part,
    TextPart,
    ToolCall,
    ToolResult,
    Usage,
)
from framestudio.services import Services
from framestudio.tools import SpendEstimate

log = logging.getLogger("framestudio.director")
#: Calls whose estimate counts against the budget.
COUNTED = frozenset({"approved", "running", "done"})


# ---------------------------------------------------------------- parts


def part_json(part: Part, image_asset: str | None = None) -> dict[str, Any]:
    if isinstance(part, TextPart):
        return {"type": "text", "text": part.text}
    if isinstance(part, ToolCall):
        return {
            "type": "tool_call",
            "call_id": part.id,
            "name": part.name,
            "arguments": part.arguments,
        }
    if isinstance(part, ToolResult):
        return {
            "type": "tool_result",
            "call_id": part.call_id,
            "content": part.content,
            "is_error": part.is_error,
        }
    return {"type": "image", "asset_id": image_asset}


def _image(services: Services, session: Session, asset_id: str) -> Part:
    from framestudio.jobs.base import JobError
    from framestudio.library.describe import image_for_llm

    asset = session.get(Asset, asset_id)
    if asset is None or asset.deleted_at is not None:
        return TextPart(f"[picture {asset_id} is no longer in the library]")
    try:
        return image_for_llm(services, asset)
    except JobError:
        return TextPart(f"[picture {asset_id} could not be read]")


def to_message(services: Services, session: Session, row: DirectorMessage) -> Message:
    parts: list[Part] = []
    for item in row.parts or []:
        kind = item.get("type")
        if kind == "text":
            parts.append(TextPart(item.get("text") or ""))
        elif kind == "image" and item.get("asset_id"):
            parts.append(_image(services, session, item["asset_id"]))
        elif kind == "tool_call":
            parts.append(ToolCall(item["call_id"], item["name"], item.get("arguments") or {}))
        elif kind == "tool_result":
            parts.append(
                ToolResult(item["call_id"], item.get("content") or "", bool(item.get("is_error")))
            )
    return Message(row.role, tuple(parts), dict(row.native or {}))  # type: ignore[arg-type]


def merge_users(messages: list[Message]) -> list[Message]:
    """Consecutive user messages as one (tool results, then what the user
    wrote), which every provider takes."""
    out: list[Message] = []
    for message in messages:
        if out and message.role == "user" and out[-1].role == "user":
            results = [p for p in (*out[-1].parts, *message.parts) if isinstance(p, ToolResult)]
            rest = [p for p in (*out[-1].parts, *message.parts) if not isinstance(p, ToolResult)]
            out[-1] = Message("user", tuple(results + rest))
        else:
            out.append(message)
    return out


# ---------------------------------------------------------------- rows


def next_seq(session: Session, session_id: str) -> int:
    last = session.scalar(
        select(func.max(DirectorMessage.seq)).where(DirectorMessage.session_id == session_id)
    )
    return int(last or 0) + 1


def add_message(
    session: Session,
    session_id: str,
    role: str,
    kind: str,
    parts: list[dict[str, Any]],
    **extra: Any,
) -> DirectorMessage:
    row = DirectorMessage(
        session_id=session_id,
        seq=next_seq(session, session_id),
        role=role,
        kind=kind,
        parts=parts,
        **extra,
    )
    session.add(row)
    session.flush()
    return row


def messages(session: Session, session_id: str) -> list[DirectorMessage]:
    return list(
        session.scalars(
            select(DirectorMessage)
            .where(DirectorMessage.session_id == session_id)
            .order_by(DirectorMessage.seq)
        ).all()
    )


def last_message(session: Session, session_id: str) -> DirectorMessage | None:
    return session.scalars(
        select(DirectorMessage)
        .where(DirectorMessage.session_id == session_id, DirectorMessage.kind != "notice")
        .order_by(DirectorMessage.seq.desc())
        .limit(1)
    ).first()


def calls_of(session: Session, message_id: str) -> list[DirectorToolCall]:
    return list(
        session.scalars(
            select(DirectorToolCall)
            .where(DirectorToolCall.message_id == message_id)
            .order_by(DirectorToolCall.position)
        ).all()
    )


def open_calls(session: Session, session_id: str) -> list[DirectorToolCall]:
    """Calls of the last assistant message that have no result yet."""
    last = last_message(session, session_id)
    if last is None or last.role != "assistant":
        return []
    return [c for c in calls_of(session, last.id) if c.status in OPEN]


def finish_call(
    call: DirectorToolCall,
    status: str,
    *,
    result: dict[str, Any] | None = None,
    error: str | None = None,
    images: list[str] | None = None,
) -> None:
    call.status = status
    call.result = result
    call.error = error
    call.images = images or []
    call.finished_at = utcnow()


def results_message(session: Session, session_id: str, assistant: DirectorMessage) -> None:
    """The tool results answering ``assistant``'s calls (all finished)."""
    import json

    parts: list[dict[str, Any]] = []
    images: list[str] = []
    for call in calls_of(session, assistant.id):
        if call.status == "done":
            content = json.dumps(call.result, ensure_ascii=False)
            parts.append(part_json(ToolResult(call.call_id, content)))
        else:
            reason = call.error or "Not run."
            parts.append(part_json(ToolResult(call.call_id, reason, is_error=True)))
        images += call.images or []
    for asset_id in images:
        parts.append({"type": "image", "asset_id": asset_id})
    add_message(session, session_id, "user", "results", parts)


# ---------------------------------------------------------------- reading


def usage(session: Session, row: DirectorSession) -> DirectorUsage:
    tokens = DirectorTokens()
    llm_cost = 0.0
    for usage_json, cost in session.execute(
        select(DirectorMessage.usage, DirectorMessage.cost_usd).where(
            DirectorMessage.session_id == row.id, DirectorMessage.role == "assistant"
        )
    ):
        used = DirectorTokens.model_validate(usage_json or {})
        tokens = DirectorTokens(
            input_tokens=tokens.input_tokens + used.input_tokens,
            output_tokens=tokens.output_tokens + used.output_tokens,
            cache_read_tokens=tokens.cache_read_tokens + used.cache_read_tokens,
            cache_write_tokens=tokens.cache_write_tokens + used.cache_write_tokens,
        )
        llm_cost += cost or 0.0
    spent, gpu = session.execute(
        select(
            func.coalesce(func.sum(DirectorToolCall.cost_usd), 0.0),
            func.coalesce(func.sum(DirectorToolCall.gpu_seconds), 0.0),
        ).where(DirectorToolCall.session_id == row.id, DirectorToolCall.status.in_(COUNTED))
    ).one()
    return DirectorUsage(
        tokens=tokens,
        llm_cost_usd=round(llm_cost, 6),
        generation_cost_usd=round(float(spent), 6),
        gpu_seconds=round(float(gpu), 3),
        budget_usd=row.budget_usd,
        budget_gpu_minutes=row.budget_gpu_minutes,
        remaining_usd=round(row.budget_usd - llm_cost - float(spent), 6),
        remaining_gpu_minutes=round(row.budget_gpu_minutes - float(gpu) / 60, 3),
    )


def call_out(call: DirectorToolCall) -> DirectorCallOut:
    return DirectorCallOut(
        id=call.id,
        call_id=call.call_id,
        name=call.name,
        permission=call.permission,  # type: ignore[arg-type]
        status=call.status,  # type: ignore[arg-type]
        arguments=call.arguments or {},
        result=call.result,
        error=call.error,
        images=list(call.images or []),
        estimate=SpendEstimate.model_validate(call.estimate) if call.estimate else None,
        cost_usd=call.cost_usd,
        gpu_seconds=call.gpu_seconds,
        created_at=call.created_at,
        finished_at=call.finished_at,
    )


def message_out(session: Session, row: DirectorMessage) -> DirectorMessageOut:
    calls = calls_of(session, row.id) if row.role == "assistant" else []
    return DirectorMessageOut(
        id=row.id,
        seq=row.seq,
        role=row.role,  # type: ignore[arg-type]
        kind=row.kind,  # type: ignore[arg-type]
        parts=[DirectorPart.model_validate(p) for p in row.parts or []],
        model=row.model,
        stop_reason=row.stop_reason,
        usage=DirectorTokens.model_validate(row.usage) if row.usage else None,
        cost_usd=row.cost_usd,
        tool_calls=[call_out(c) for c in calls],
        created_at=row.created_at,
    )


def session_out(services: Services, session: Session, row: DirectorSession) -> DirectorSessionOut:
    waiting = session.scalar(
        select(func.count()).where(
            DirectorToolCall.session_id == row.id, DirectorToolCall.status.in_(WAITING)
        )
    )
    effective = row.model or services.llm_registry.effective("director")
    return DirectorSessionOut(
        id=row.id,
        project_id=row.project_id,
        title=row.title,
        model=row.model,
        effective_model=effective,
        status=row.status,  # type: ignore[arg-type]
        error=row.error,
        budget_usd=row.budget_usd,
        budget_gpu_minutes=row.budget_gpu_minutes,
        auto_approve=row.auto_approve,
        usage=usage(session, row),
        waiting=int(waiting or 0),
        archived=row.archived,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def detail(services: Services, session: Session, row: DirectorSession) -> DirectorSessionDetail:
    return DirectorSessionDetail(
        **session_out(services, session, row).model_dump(),
        summary=row.summary,
        messages=[message_out(session, m) for m in messages(session, row.id)],
    )


def create(services: Services, body: DirectorSessionCreate) -> DirectorSessionDetail:
    with services.db.session() as session:
        if body.project_id is not None:
            project = session.get(Project, body.project_id)
            if project is None or project.deleted_at is not None:
                raise LookupError("project")
        row = DirectorSession(
            project_id=body.project_id,
            title=body.title.strip(),
            model=body.model,
            budget_usd=body.budget_usd,
            budget_gpu_minutes=body.budget_gpu_minutes,
            auto_approve=body.auto_approve,
        )
        session.add(row)
        session.flush()
        return detail(services, session, row)


def list_sessions(
    services: Services, project_id: str | None, archived: bool = False
) -> list[DirectorSessionOut]:
    with services.db.session() as session:
        query = select(DirectorSession).where(DirectorSession.archived.is_(archived))
        if project_id == "none":
            query = query.where(DirectorSession.project_id.is_(None))
        elif project_id is not None:
            query = query.where(DirectorSession.project_id == project_id)
        rows = session.scalars(query.order_by(DirectorSession.updated_at.desc())).all()
        return [session_out(services, session, r) for r in rows]


def get(services: Services, session_id: str) -> DirectorSessionDetail:
    with services.db.session() as session:
        row = session.get(DirectorSession, session_id)
        if row is None:
            raise LookupError("session")
        return detail(services, session, row)


def patch(services: Services, session_id: str, body: DirectorSessionPatch) -> DirectorSessionDetail:
    with services.db.session() as session:
        row = session.get(DirectorSession, session_id)
        if row is None:
            raise LookupError("session")
        for key, value in body.model_dump(exclude_unset=True).items():
            if value is not None:
                setattr(row, key, value.strip() if isinstance(value, str) else value)
        row.updated_at = utcnow()
        session.flush()
        return detail(services, session, row)


def usage_of(response_usage: Usage) -> dict[str, int]:
    return DirectorTokens(
        input_tokens=response_usage.input_tokens,
        output_tokens=response_usage.output_tokens,
        cache_read_tokens=response_usage.cache_read_tokens,
        cache_write_tokens=response_usage.cache_write_tokens,
    ).model_dump()
