"""Element tools: characters, locations and props with @handles (M4.1)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from framestudio.db.models import Element
from framestudio.library import elements as el
from framestudio.tools.base import Tool, ToolContext, ToolError, to_thread
from framestudio.tools.library_tools import check_assets

DESCRIPTION_CHARS = 600


class ElementBrief(BaseModel):
    id: str
    #: Write it as @handle in prompts.
    handle: str
    name: str
    category: el.Category
    status: el.Status
    description: str
    #: Asset ids of its pictures; the first is the primary one.
    pictures: list[str]
    #: None: a global element, usable in every project.
    project_id: str | None
    version: int


def element_brief(out: el.ElementOut, full: bool = False) -> ElementBrief:
    description = out.description
    if not full and len(description) > DESCRIPTION_CHARS:
        description = description[: DESCRIPTION_CHARS - 1] + "…"
    return ElementBrief(
        id=out.id,
        handle=out.handle,
        name=out.name,
        category=out.category,
        status=out.status,
        description=description,
        pictures=[m.asset_id for m in out.media],
        project_id=out.project_id,
        version=out.version,
    )


class ListElements(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str | None = Field(default=None, max_length=200, description="Name, handle or words.")
    category: Literal["character", "location", "prop"] | None = None


class ElementList(BaseModel):
    elements: list[ElementBrief]


async def list_elements(ctx: ToolContext, args: ListElements) -> ElementList:
    found = await to_thread(
        el.list_elements,
        ctx.services,
        project_id=ctx.project_id,
        category=args.category,
        q=args.query,
    )
    return ElementList(elements=[element_brief(e) for e in found])


class CreateElement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    category: Literal["character", "location", "prop"]
    description: str = Field(
        default="",
        max_length=10_000,
        description="How it looks, for models that take words instead of pictures.",
    )
    handle: str | None = Field(
        default=None,
        description="Lowercase letters, digits, - and _. Made from the name when left out.",
    )
    pictures: list[str] = Field(
        default_factory=list, max_length=20, description="Asset ids; the first is the primary."
    )
    ready: bool = Field(default=False, description="Mark it ready for use (else a draft).")
    global_element: bool = Field(
        default=False, description="Make it global (every project) instead of this project's."
    )


async def create_element(ctx: ToolContext, args: CreateElement) -> ElementBrief:
    await to_thread(check_assets, ctx, args.pictures)
    try:
        body = el.ElementCreate(
            name=args.name,
            handle=args.handle,
            category=args.category,
            status="ready" if args.ready else "draft",
            description=args.description,
            project_id=None if args.global_element else ctx.project_id,
            asset_ids=list(dict.fromkeys(args.pictures)),
        )
    except ValueError as exc:
        raise ToolError("invalid", str(exc)) from None
    out = await to_thread(el.create_element, ctx.services, body)
    return element_brief(out, full=True)


class UpdateElement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    element: str = Field(description="The element's id or @handle.")
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=10_000)
    category: Literal["character", "location", "prop"] | None = None
    ready: bool | None = None
    add_pictures: list[str] = Field(default_factory=list, max_length=20)
    remove_pictures: list[str] = Field(default_factory=list, max_length=50)
    primary_picture: str | None = Field(
        default=None, description="An asset id (one of its pictures) to put first."
    )


def _find(ctx: ToolContext, ref: str) -> str:
    """An element id visible here from an id or @handle."""
    handle = ref.strip().lstrip("@").lower()
    with ctx.services.db.session() as session:
        element = session.get(Element, ref)
        if element is not None and ctx.in_scope(element.project_id):
            return element.id
        scopes = [ctx.project_id, "global"] if ctx.project_id else ["global"]
        for scope in scopes:  # the project's own handle wins over a global one
            found = session.query(Element).filter_by(scope_key=scope, handle=handle).first()
            if found is not None:
                return found.id
    raise ToolError("not_found", f"No element {ref!r} here. list_elements shows them.")


async def update_element(ctx: ToolContext, args: UpdateElement) -> ElementBrief:
    element_id = await to_thread(_find, ctx, args.element)
    await to_thread(check_assets, ctx, [*args.add_pictures])
    fields: dict[str, object] = {}
    for key in ("name", "description", "category"):
        value = getattr(args, key)
        if value is not None:
            fields[key] = value
    if args.ready is not None:
        fields["status"] = "ready" if args.ready else "draft"
    out = None
    if fields:
        out = await to_thread(
            el.patch_element, ctx.services, element_id, el.ElementPatch.model_validate(fields)
        )
    if args.add_pictures or args.remove_pictures or args.primary_picture:
        current = await to_thread(el.get_element, ctx.services, element_id)
        assert current is not None
        order = [m.asset_id for m in current.media if m.asset_id not in args.remove_pictures]
        order += [a for a in args.add_pictures if a not in order]
        if args.primary_picture is not None:
            if args.primary_picture not in order:
                raise ToolError("invalid", "The primary picture must be one of its pictures.")
            order.remove(args.primary_picture)
            order.insert(0, args.primary_picture)
        out = await to_thread(el.order_media, ctx.services, element_id, order)
    if out is None:
        out = await to_thread(el.get_element, ctx.services, element_id)
    assert out is not None
    return element_brief(out, full=True)


TOOLS = [
    Tool(
        name="list_elements",
        description=(
            "The characters, locations and props usable here (this project's and global "
            "ones), with their @handles, descriptions and pictures."
        ),
        permission="read",
        input=ListElements,
        output=ElementList,
        run=list_elements,
    ),
    Tool(
        name="create_element",
        description=(
            "Create a character, location or prop with a description and pictures; its "
            "@handle can then be used in prompts to keep it consistent."
        ),
        permission="write",
        input=CreateElement,
        output=ElementBrief,
        run=create_element,
    ),
    Tool(
        name="update_element",
        description="Change an element's name, description, category, readiness or pictures.",
        permission="write",
        input=UpdateElement,
        output=ElementBrief,
        run=update_element,
    ),
]
