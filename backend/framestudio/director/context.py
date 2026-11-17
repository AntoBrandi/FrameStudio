"""What the Director knows at each turn (plan step M6.2): its instructions,
the project (brief, elements, storyboard, recent results), and a summary
standing in for older messages once a session grows long (compaction)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from framestudio.db.models import (
    Asset,
    DirectorMessage,
    Element,
    Generation,
    Project,
    Scene,
    Shot,
)
from framestudio.llm.base import ImagePart, Message, TextPart, ToolCall, ToolResult

BRIEF_CHARS = 4000
ELEMENTS = 40
RECENT = 8
#: Characters a picture counts as when sizing the conversation.
IMAGE_CHARS = 4000
#: Characters of a tool result kept in a compaction transcript.
RESULT_CHARS = 600

SYSTEM = """\
You are the Director in FrameStudio, a studio app for making images and video \
with AI models. You help the user plan and produce their project: read the \
brief, create elements (characters, locations, props) so they stay \
consistent, write shot lists, generate keyframes and clips, look at the \
results and fix what is wrong.

How you work:
- Act through the tools; they are the app's own functions. Ids come from tool \
results: never invent one.
- In prompts, name elements with @handle and camera moves with #move \
(cinema_options lists the moves and the ids for shot controls).
- Generating costs money (hosted models) or GPU time (local models). The user \
approves each generate call, and the session has a budget. Estimate first when \
unsure; make one or two, look at them with view_image, then make more.
- After generate_image or generate_video, call get_job with wait_seconds to \
wait for the results.
- Use ask_user only for decisions that are the user's: story, taste, budget. \
Do not ask what a tool can tell you.
- Keep chat short: say what you did and what comes next. Number the prompts \
you propose.
"""

COMPACT_SYSTEM = """\
You summarize a working session between a user and the Director of a video \
studio app so it can continue without the full transcript. Keep every \
decision, preference, id (assets, elements, shots, jobs), open question and \
next step. Plain prose and short lists; no preamble."""

COMPACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
}


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def project_context(session: Session, project_id: str | None) -> str:
    """The project as the Director sees it at the start of each turn."""
    if project_id is None:
        return "You are working in the global library (no project is open)."
    project = session.get(Project, project_id)
    if project is None:
        return "The project was deleted."
    lines = [f"# Project: {project.name}"]
    if project.description:
        lines.append(project.description)
    brief = project.brief or ""
    if brief.strip() and any(
        line.strip() and not line.startswith("#") for line in brief.splitlines()
    ):
        lines += ["", "## Brief", _cut(brief, BRIEF_CHARS)]
    elements = session.scalars(
        select(Element)
        .where(Element.scope_key.in_([project_id, "global"]))
        .order_by(Element.scope_key != project_id, Element.name)
        .limit(ELEMENTS)
    ).all()
    if elements:
        lines += ["", "## Elements"]
        for e in elements:
            where = "" if e.project_id else " (global)"
            desc = f": {_cut(e.description, 160)}" if e.description else ""
            lines.append(f"- @{e.handle} ({e.category}{where}) {e.name}{desc}")
    scenes = session.scalar(select(func.count()).where(Scene.project_id == project_id)) or 0
    shots = session.scalars(
        select(Shot).where(Shot.project_id == project_id, Shot.archived.is_(False))
    ).all()
    if scenes or shots:
        planned = sum(1 for s in shots if s.scene_id is not None)
        lines += [
            "",
            f"## Storyboard\n{scenes} scene(s), {planned} shot(s) in them, "
            f"{len(shots) - planned} outside. read_shot_list shows them.",
        ]
    recent = session.execute(
        select(Asset, Generation)
        .outerjoin(Generation, Generation.id == Asset.source_generation_id)
        .where(Asset.project_id == project_id, Asset.deleted_at.is_(None))
        .order_by(Asset.created_at.desc())
        .limit(RECENT)
    ).all()
    if recent:
        lines += ["", "## Recent assets (newest first)"]
        for asset, generation in recent:
            made = (
                f'{generation.model_id}: "{_cut(generation.prompt, 100)}"'
                if generation
                else (asset.original_name or "uploaded")
            )
            lines.append(f"- {asset.id} {asset.kind} {made}")
    return "\n".join(lines)


def system_prompt(session: Session, project_id: str | None, skills: str = "") -> str:
    parts = [SYSTEM, project_context(session, project_id)]
    if skills:
        parts.append(skills)
    return "\n\n".join(parts)


# ---------------------------------------------------------------- compaction


def size(message: Message) -> int:
    """Rough size of a message in characters (about four per token)."""
    total = 0
    for part in message.parts:
        if isinstance(part, TextPart):
            total += len(part.text)
        elif isinstance(part, ImagePart):
            total += IMAGE_CHARS
        elif isinstance(part, ToolCall):
            total += len(part.name) + len(json.dumps(part.arguments))
        elif isinstance(part, ToolResult):
            total += len(part.content)
    return total


def cut_point(rows: list[DirectorMessage], sizes: list[int], keep: int) -> int | None:
    """Index of the first message to keep: a message the user typed, with at
    most ``keep`` characters from there on. None when no such point leaves
    anything to summarize."""
    tail = 0
    best: int | None = None
    for index in range(len(rows) - 1, 0, -1):
        tail += sizes[index]
        if tail > keep:
            break
        if rows[index].kind == "user":
            best = index
    return best


def transcript(rows: list[DirectorMessage], previous: str) -> str:
    lines = []
    if previous:
        lines += ["Summary of what came before:", previous, ""]
    for row in rows:
        for part in row.parts or []:
            kind = part.get("type")
            if kind == "text" and part.get("text"):
                who = "User" if row.role == "user" else "Director"
                lines.append(f"{who}: {part['text']}")
            elif kind == "tool_call":
                args = json.dumps(part.get("arguments") or {}, ensure_ascii=False)
                lines.append(f"Director called {part.get('name')}({_cut(args, RESULT_CHARS)})")
            elif kind == "tool_result":
                label = "error" if part.get("is_error") else "result"
                lines.append(f"  {label}: {_cut(part.get('content') or '', RESULT_CHARS)}")
            elif kind == "image":
                lines.append(f"  [picture {part.get('asset_id')}]")
    return "\n".join(lines)
