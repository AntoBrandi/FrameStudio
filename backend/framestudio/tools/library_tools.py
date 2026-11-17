"""Library tools: find and look at assets, folders, moving, the project brief."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from framestudio.db.models import Asset, Folder, Generation
from framestudio.library import assets as lib
from framestudio.library import projects as proj
from framestudio.library.describe import image_for_llm
from framestudio.tools.base import Tool, ToolContext, ToolError, WithImages, to_thread

PROMPT_CHARS = 300


class AssetBrief(BaseModel):
    """An asset as a model needs to know it."""

    id: str
    kind: Literal["image", "video", "audio"]
    name: str | None
    caption: str | None
    tags: list[str]
    width: int | None
    height: int | None
    duration: float | None
    project_id: str | None
    folder_id: str | None
    liked: bool
    #: The model that made it (None: uploaded).
    model: str | None
    #: The prompt it was made from, shortened.
    prompt: str | None
    created_at: datetime


def brief(asset: lib.AssetOut) -> AssetBrief:
    prompt = asset.generation.prompt if asset.generation else None
    if prompt and len(prompt) > PROMPT_CHARS:
        prompt = prompt[: PROMPT_CHARS - 1] + "…"
    return AssetBrief(
        id=asset.id,
        kind=asset.kind,
        name=asset.original_name,
        caption=asset.caption,
        tags=asset.tags,
        width=asset.width,
        height=asset.height,
        duration=asset.duration,
        project_id=asset.project_id,
        folder_id=asset.folder_id,
        liked=asset.favorite,
        model=asset.generation.model_id if asset.generation else None,
        prompt=prompt,
        created_at=asset.created_at,
    )


def load_asset(ctx: ToolContext, asset_id: str) -> lib.AssetOut:
    """An asset this call may use, or a ToolError."""
    with ctx.services.db.session() as session:
        out = lib.load_out(session, asset_id)
    if out is None or out.deleted_at is not None or not ctx.in_scope(out.project_id):
        raise ToolError("not_found", f"Asset {asset_id} not found here.")
    return out


def check_assets(ctx: ToolContext, asset_ids: list[str]) -> None:
    with ctx.services.db.session() as session:
        for asset_id in asset_ids:
            asset = session.get(Asset, asset_id)
            if asset is None or asset.deleted_at is not None or not ctx.in_scope(asset.project_id):
                raise ToolError("not_found", f"Asset {asset_id} not found here.")


def check_folder(ctx: ToolContext, folder_id: str | None) -> None:
    if folder_id is None:
        return
    with ctx.services.db.session() as session:
        folder = session.get(Folder, folder_id)
        if folder is None or folder.project_id != ctx.project_id:
            raise ToolError("not_found", f"Folder {folder_id} not found here.")


# ------------------------------------------------------------ search_assets


class SearchAssets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(
        default=None,
        max_length=500,
        description=(
            "Words to find in names, captions, tags, notes and prompts. Also takes "
            "type:image, model:<id>, is:liked, after:2026-01-01, before:…"
        ),
    )
    kind: Literal["image", "video", "audio"] | None = None
    folder_id: str | None = Field(default=None, description="Only this folder of the project.")
    where: Literal["project", "global", "both"] = Field(
        default="both",
        description="This project's assets, the global library's, or both.",
    )
    liked: bool | None = None
    limit: int = Field(default=20, ge=1, le=50)


class AssetsFound(BaseModel):
    total: int
    items: list[AssetBrief]


async def search_assets(ctx: ToolContext, args: SearchAssets) -> AssetsFound:
    if ctx.project_id is None or args.where == "global":
        project: str | None = "none" if ctx.project_id is not None else None
    elif args.where == "project":
        project = ctx.project_id
    else:
        project = None  # both: filtered to the two below
    if args.folder_id is not None:
        await to_thread(check_folder, ctx, args.folder_id)
    query = lib.AssetQuery(
        project_id=project,
        folder_id=args.folder_id,
        kinds=[args.kind] if args.kind else [],
        liked=args.liked,
        q=args.query,
    )
    if project is None and ctx.project_id is not None:
        # Both places: ask for more and keep this project's and global ones.
        page = await to_thread(lib.query_assets, ctx.services, query, limit=500)
        items = [a for a in page.items if ctx.in_scope(a.project_id)]
        return AssetsFound(total=len(items), items=[brief(a) for a in items[: args.limit]])
    page = await to_thread(lib.query_assets, ctx.services, query, limit=args.limit)
    return AssetsFound(total=page.total, items=[brief(a) for a in page.items])


# ------------------------------------------------------------ get_asset


class AssetRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: str


class MadeWith(BaseModel):
    generation_id: str
    model: str
    prompt: str
    seed: int | None
    params: dict[str, str | int | float | bool | None]
    references: list[str]
    start_frame: str | None
    end_frame: str | None


class AssetDetail(AssetBrief):
    notes: str
    #: Where to see it (relative to the app).
    preview_url: str
    made_with: MadeWith | None


async def get_asset(ctx: ToolContext, args: AssetRef) -> AssetDetail:
    asset = await to_thread(load_asset, ctx, args.asset_id)
    made = None
    if asset.generation is not None:
        g = asset.generation
        made = MadeWith(
            generation_id=g.id,
            model=g.model_id,
            prompt=g.prompt,
            seed=g.seed,
            params={k: v for k, v in g.params.items() if isinstance(v, (str, int, float, bool))},
            references=g.references,
            start_frame=g.start_frame,
            end_frame=g.end_frame,
        )
    return AssetDetail(
        **brief(asset).model_dump(),
        notes=asset.notes,
        preview_url=asset.preview_url or asset.thumb_url or asset.url,
        made_with=made,
    )


# ------------------------------------------------------------ view_image


class ImageView(BaseModel):
    asset: AssetBrief
    #: What the model is shown: the picture, or a clip's poster frame.
    shown: Literal["image", "poster_frame"]
    preview_url: str


async def view_image(ctx: ToolContext, args: AssetRef) -> WithImages[ImageView]:
    out = await to_thread(load_asset, ctx, args.asset_id)

    def picture() -> object:
        with ctx.services.db.session() as session:
            row = session.get(Asset, args.asset_id)
            assert row is not None
            if row.kind == "audio" or (row.kind == "video" and not row.poster_path):
                raise ToolError(
                    "invalid", "Only pictures and clips with a poster frame can be viewed."
                )
            return image_for_llm(ctx.services, row)

    from framestudio.jobs.base import JobError

    try:
        image = await to_thread(picture)
    except JobError as exc:
        raise ToolError("invalid", exc.message) from None
    return WithImages(
        ImageView(
            asset=brief(out),
            shown="image" if out.kind == "image" else "poster_frame",
            preview_url=out.preview_url or out.thumb_url or out.url,
        ),
        (image,),  # type: ignore[arg-type]
        (out.id,),
    )


# ------------------------------------------------------------ folders


class CreateFolder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    color: proj.FolderColor = "tungsten"


class FolderBrief(BaseModel):
    id: str
    name: str
    color: str
    asset_count: int
    project_id: str | None


async def create_folder(ctx: ToolContext, args: CreateFolder) -> FolderBrief:
    out = await to_thread(
        proj.create_folder,
        ctx.services,
        proj.FolderCreate(name=args.name, color=args.color, project_id=ctx.project_id),
    )
    return FolderBrief(
        id=out.id,
        name=out.name,
        color=out.color,
        asset_count=out.asset_count,
        project_id=out.project_id,
    )


class ListFolders(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FolderList(BaseModel):
    folders: list[FolderBrief]


async def list_folders(ctx: ToolContext, _args: ListFolders) -> FolderList:
    found = await to_thread(proj.list_folders, ctx.services, ctx.project_id, None, "manual")
    return FolderList(
        folders=[
            FolderBrief(
                id=f.id,
                name=f.name,
                color=f.color,
                asset_count=f.asset_count,
                project_id=f.project_id,
            )
            for f in found
        ]
    )


class MoveAssets(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_ids: list[str] = Field(min_length=1, max_length=200)
    folder_id: str | None = Field(
        default=None,
        description="The destination folder; none for the project's top level.",
    )


class Moved(BaseModel):
    moved: int


async def move_assets(ctx: ToolContext, args: MoveAssets) -> Moved:
    await to_thread(check_assets, ctx, args.asset_ids)
    await to_thread(check_folder, ctx, args.folder_id)
    count = await to_thread(
        lib.move_assets,
        ctx.services,
        lib.MoveAssets(
            asset_ids=list(dict.fromkeys(args.asset_ids)),
            folder_id=args.folder_id,
            project_id=ctx.project_id,
        ),
    )
    return Moved(moved=count)


# ------------------------------------------------------------ the brief


class ReadBrief(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Brief(BaseModel):
    project_id: str
    name: str
    description: str
    #: Markdown.
    brief: str


def _brief(ctx: ToolContext) -> Brief:
    project_id = ctx.require_project()
    out = proj.get_project(ctx.services, project_id)
    if out is None:
        raise ToolError("not_found", "The project is gone.")
    return Brief(project_id=out.id, name=out.name, description=out.description, brief=out.brief)


async def read_brief(ctx: ToolContext, _args: ReadBrief) -> Brief:
    return await to_thread(_brief, ctx)  # type: ignore[no-any-return]


class UpdateBrief(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=100_000, description="Markdown.")
    mode: Literal["replace", "append"] = Field(
        default="append", description="append adds the text as new paragraphs at the end."
    )


async def update_brief(ctx: ToolContext, args: UpdateBrief) -> Brief:
    def run() -> Brief:
        current = _brief(ctx)
        text = args.text.strip()
        if args.mode == "append" and current.brief.strip():
            text = current.brief.rstrip() + "\n\n" + text
        if len(text) > 200_000:
            raise ToolError("invalid", "The brief would be longer than 200,000 characters.")
        proj.patch_project(ctx.services, current.project_id, proj.ProjectPatch(brief=text))
        ctx.services.events.publish(
            "library.changed", {"scope": "projects", "id": current.project_id}
        )
        return _brief(ctx)

    return await to_thread(run)  # type: ignore[no-any-return]


def _generation_of(ctx: ToolContext, generation_id: str) -> Generation:
    with ctx.services.db.session() as session:
        generation = session.get(Generation, generation_id)
        if generation is None or not ctx.in_scope(generation.project_id):
            raise ToolError("not_found", f"Generation {generation_id} not found here.")
        session.expunge(generation)
        return generation


TOOLS = [
    Tool(
        name="search_assets",
        description=(
            "Find pictures, clips and sounds in the library by words, kind, folder or likes. "
            "Returns short descriptions with ids; use view_image to look at one."
        ),
        permission="read",
        input=SearchAssets,
        output=AssetsFound,
        run=search_assets,
    ),
    Tool(
        name="get_asset",
        description="Everything known about one asset: caption, notes, and how it was made.",
        permission="read",
        input=AssetRef,
        output=AssetDetail,
        run=get_asset,
    ),
    Tool(
        name="view_image",
        description=(
            "Look at a picture (or a clip's poster frame). The image is attached to the "
            "result so you can see it."
        ),
        permission="read",
        input=AssetRef,
        output=ImageView,
        run=view_image,
    ),
    Tool(
        name="list_folders",
        description="The project's folders (or the global library's) with their asset counts.",
        permission="read",
        input=ListFolders,
        output=FolderList,
        run=list_folders,
    ),
    Tool(
        name="create_folder",
        description="Make a folder in the project (or the global library outside a project).",
        permission="write",
        input=CreateFolder,
        output=FolderBrief,
        run=create_folder,
    ),
    Tool(
        name="move_assets",
        description="Move assets into a folder of the project, or to its top level.",
        permission="write",
        input=MoveAssets,
        output=Moved,
        run=move_assets,
    ),
    Tool(
        name="read_brief",
        description="The project's name, description and brief (markdown).",
        permission="read",
        input=ReadBrief,
        output=Brief,
        run=read_brief,
        needs_project=True,
    ),
    Tool(
        name="update_brief",
        description="Add to the project's brief (append) or rewrite it (replace).",
        permission="write",
        input=UpdateBrief,
        output=Brief,
        run=update_brief,
        needs_project=True,
    ),
]
