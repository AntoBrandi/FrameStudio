"""The tool layer (plan step M6.1, decision D6).

A tool is one validated function over the service layer: a name, a
description written for a language model, a permission class, a Pydantic
input model and a Pydantic output model. The same :class:`Registry` serves
the REST endpoint (``/api/tools``), the Director (M6.2) and, later, the MCP
server (M10.3), so the Director can only do what the app can do, checked the
same way.

Permission classes:

* ``read``: looks, never changes anything (search, view, estimate, ask).
* ``write``: changes the library or the project, costs nothing (folders,
  elements, the brief, the shot list).
* ``spend``: starts paid API work or GPU time (generations). A caller gets
  only the classes it is allowed (:attr:`ToolContext.allowed`); the Director
  runs spend tools only after the user approves them within a session budget.

Inside a project (:attr:`ToolContext.project_id`), tools read and change that
project and the global library only.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ValidationError

from framestudio.llm.base import TOOL_NAME, ImagePart, ToolSpec

if TYPE_CHECKING:
    from framestudio.services import Services

Permission = Literal["read", "write", "spend"]
PERMISSIONS: tuple[Permission, ...] = ("read", "write", "spend")
Caller = Literal["rest", "director", "mcp", "test"]
ErrorKind = Literal[
    "invalid", "not_found", "conflict", "forbidden", "unavailable", "spend_cap", "needs_session"
]
#: How each error kind answers over REST.
HTTP_STATUS: dict[ErrorKind, int] = {
    "invalid": 422,
    "not_found": 404,
    "conflict": 409,
    "forbidden": 403,
    "unavailable": 409,
    "spend_cap": 402,
    "needs_session": 409,
}


class ToolError(Exception):
    """A tool call that cannot be done, in words the caller (or model) can act on."""

    def __init__(self, kind: ErrorKind, message: str, problems: Iterable[str] = ()) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.message = message
        self.problems = list(problems)

    def as_text(self) -> str:
        """The error as a tool result for a language model."""
        lines = [f"{self.kind}: {self.message}"]
        lines += [f"- {p}" for p in self.problems if p != self.message]
        return "\n".join(lines)


@dataclass(frozen=True)
class WithImages[Out: BaseModel]:
    """A result plus pictures for the model to look at (``view_image``)."""

    value: Out
    images: tuple[ImagePart, ...] = ()
    #: The library assets the pictures show, so a session can store them by id.
    asset_ids: tuple[str, ...] = ()


class SpendEstimate(BaseModel):
    """What a spend tool would cost before it runs: the approval card's facts."""

    ok: bool
    problems: list[str] = []
    #: The model that would run.
    model: str | None = None
    runtime: Literal["local", "api"] | None = None
    #: Estimated US dollars (hosted models).
    cost_usd: float | None = None
    #: Estimated GPU seconds (local models).
    gpu_seconds: float | None = None
    #: Estimated wall time until the results are in.
    seconds: float | None = None
    #: What it makes, in words: "2 images on Nano Banana".
    summary: str = ""


@dataclass
class ToolContext:
    services: Services
    #: The project the call works in (None: the global library).
    project_id: str | None = None
    caller: Caller = "rest"
    allowed: frozenset[Permission] = frozenset(PERMISSIONS)
    #: The Director session making the call (M6.2).
    session_id: str | None = None
    #: Asks the user and waits for the answers; only inside a Director session.
    ask: Callable[[Any], Awaitable[Any]] | None = None

    def require_project(self) -> str:
        if self.project_id is None:
            raise ToolError("invalid", "This tool works inside a project; open one first.")
        return self.project_id

    def in_scope(self, project_id: str | None) -> bool:
        """Whether something in ``project_id`` may be used here: this project's
        things and the global library's."""
        return self.project_id is None or project_id in (None, self.project_id)

    def usage_source(self) -> str:
        return "director" if self.caller == "director" else "composer"


Runner = Callable[[ToolContext, Any], Awaitable[Any]]
Estimator = Callable[[ToolContext, Any], Awaitable[SpendEstimate]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    permission: Permission
    input: type[BaseModel]
    output: type[BaseModel]
    run: Runner
    #: Spend tools say what they would cost first (approvals, M6.2).
    estimate: Estimator | None = None
    #: Only inside a project (the brief, the shot list).
    needs_project: bool = False
    #: Waits for the user (``ask_user``); only inside a Director session.
    interactive: bool = False

    def __post_init__(self) -> None:
        if not TOOL_NAME.match(self.name):
            raise ValueError(f"bad tool name {self.name!r}")
        if self.permission == "spend" and self.estimate is None:
            raise ValueError(f"spend tool {self.name} needs an estimate")

    def spec(self) -> ToolSpec:
        """What a language model is given."""
        return ToolSpec(self.name, self.description, llm_schema(self.input))


@dataclass
class ToolOutcome:
    name: str
    #: The output model as JSON.
    result: dict[str, Any]
    images: tuple[ImagePart, ...] = ()
    image_assets: tuple[str, ...] = ()


class ToolInfo(BaseModel):
    name: str
    description: str
    permission: Permission
    needs_project: bool
    interactive: bool
    #: The arguments as JSON Schema (what REST and agents send).
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]


def _problems(exc: ValidationError) -> list[str]:
    out = []
    for error in exc.errors(include_url=False):
        where = ".".join(str(part) for part in error["loc"]) or "arguments"
        out.append(f"{where}: {error['msg']}")
    return out


def translate(exc: BaseException) -> ToolError | None:
    """The service layer's exceptions as tool errors (None: a bug, re-raise)."""
    from framestudio.catalog import ParamError
    from framestudio.cinema.keyframes import ShotError
    from framestudio.generation import UnknownModelError
    from framestudio.library.elements import ElementConflictError
    from framestudio.library.projects import ConflictError
    from framestudio.providers.base import ProviderError

    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, ValidationError):
        return ToolError("invalid", "The arguments do not fit the tool.", _problems(exc))
    if isinstance(exc, ParamError):
        return ToolError("invalid", "; ".join(exc.problems), exc.problems)
    if isinstance(exc, (UnknownModelError, ShotError)):
        return ToolError("invalid", str(exc))
    if isinstance(exc, (ElementConflictError, ConflictError)):
        return ToolError("conflict", str(exc))
    if isinstance(exc, LookupError):
        what = str(exc).strip("'\"") or "item"
        return ToolError("not_found", f"{what.capitalize()} not found.")
    if isinstance(exc, ProviderError):
        kind: ErrorKind = "spend_cap" if exc.code == "spend_cap" else "unavailable"
        return ToolError(kind, exc.message)
    return None


class Registry:
    def __init__(self, tools: Iterable[Tool]) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"tool {tool.name} registered twice")
            self._tools[tool.name] = tool

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter(self._tools.values())

    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError("not_found", f"There is no tool called {name!r}.")
        return tool

    def info(self) -> list[ToolInfo]:
        return [
            ToolInfo(
                name=t.name,
                description=t.description,
                permission=t.permission,
                needs_project=t.needs_project,
                interactive=t.interactive,
                input_schema=llm_schema(t.input),
                output_schema=llm_schema(t.output),
            )
            for t in self._tools.values()
        ]

    def specs(self, permissions: Iterable[Permission] = PERMISSIONS) -> tuple[ToolSpec, ...]:
        """Tool definitions for a model, limited to these permission classes."""
        allowed = set(permissions)
        return tuple(t.spec() for t in self._tools.values() if t.permission in allowed)

    def parse(self, name: str, arguments: dict[str, Any] | None) -> tuple[Tool, BaseModel]:
        tool = self.get(name)
        try:
            return tool, tool.input.model_validate(arguments or {})
        except ValidationError as exc:
            raise ToolError(
                "invalid", "The arguments do not fit the tool.", _problems(exc)
            ) from None

    def _check(self, ctx: ToolContext, tool: Tool) -> None:
        if tool.permission not in ctx.allowed:
            raise ToolError(
                "forbidden",
                f"{tool.name} is a {tool.permission} tool, which this caller may not use.",
            )
        if tool.needs_project:
            ctx.require_project()
        if tool.interactive and ctx.ask is None:
            raise ToolError("needs_session", f"{tool.name} works only inside a Director session.")

    async def invoke(
        self, ctx: ToolContext, name: str, arguments: dict[str, Any] | None
    ) -> ToolOutcome:
        """Validate, check the permission, run. Failures are :class:`ToolError`."""
        tool, args = self.parse(name, arguments)
        self._check(ctx, tool)
        try:
            value = await tool.run(ctx, args)
        except Exception as exc:
            error = translate(exc)
            if error is None:
                raise
            raise error from None
        images: tuple[ImagePart, ...] = ()
        assets: tuple[str, ...] = ()
        if isinstance(value, WithImages):
            value, images, assets = value.value, value.images, value.asset_ids
        if not isinstance(value, tool.output):
            value = tool.output.model_validate(value)
        return ToolOutcome(name, value.model_dump(mode="json"), images, assets)

    async def estimate(
        self, ctx: ToolContext, name: str, arguments: dict[str, Any] | None
    ) -> SpendEstimate:
        """What running the tool would cost (free for read and write tools)."""
        tool, args = self.parse(name, arguments)
        if tool.estimate is None:
            return SpendEstimate(ok=True, summary="Free")
        if tool.needs_project:
            ctx.require_project()
        try:
            return await tool.estimate(ctx, args)
        except Exception as exc:
            error = translate(exc)
            if error is None:
                raise
            return SpendEstimate(ok=False, problems=error.problems or [error.message])


# ---------------------------------------------------------------- schemas

#: Keywords some providers refuse in tool schemas (OpenAI's strict mode);
#: the server validates the full constraints anyway.
_DROP = frozenset({"title", "default", "examples", "discriminator", "minLength", "maxLength"})


def llm_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The input model's JSON Schema as every provider takes it: references
    inlined, no titles or defaults (descriptions kept)."""
    schema = model.model_json_schema()
    defs: dict[str, Any] = schema.pop("$defs", {})

    def visit(node: Any, seen: tuple[str, ...]) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                name = ref.removeprefix("#/$defs/")
                if name in seen:
                    raise ValueError(f"recursive schema {name} cannot be inlined")
                target = copy.deepcopy(defs[name])
                extra = {k: v for k, v in node.items() if k != "$ref"}
                target.update(extra)
                return visit(target, (*seen, name))
            out = {}
            for key, value in node.items():
                if key in _DROP and not (key == "title" and isinstance(value, dict)):
                    continue
                if key == "properties" and isinstance(value, dict):
                    out[key] = {k: visit(v, seen) for k, v in value.items()}
                else:
                    out[key] = visit(value, seen)
            # {"anyOf": [X]} after dropping is just X.
            any_of = out.get("anyOf")
            if isinstance(any_of, list) and len(any_of) == 1 and len(out) == 1:
                return any_of[0]
            return out
        if isinstance(node, list):
            return [visit(v, seen) for v in node]
        return node

    result: dict[str, Any] = visit(schema, ())
    result.setdefault("type", "object")
    result.setdefault("properties", {})
    return result


async def to_thread(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(func, *args, **kwargs)
