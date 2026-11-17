"""What the Director API sends and takes (plan steps M6.2, M6.3)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from framestudio.tools import SpendEstimate
from framestudio.tools.story_tools import Answer

SessionStatus = Literal["idle", "running", "waiting", "error"]
CallStatus = Literal[
    "pending", "approval", "question", "approved", "running", "done", "error", "denied", "cancelled"
]
#: Calls that still need something (the loop, an approval, an answer).
OPEN: frozenset[str] = frozenset({"pending", "approval", "question", "approved", "running"})
WAITING: frozenset[str] = frozenset({"approval", "question"})


class DirectorSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str | None = None
    title: str = Field(default="", max_length=120)
    #: "provider/model"; empty for the Director's model in Settings.
    model: str = Field(default="", max_length=160)
    budget_usd: float = Field(default=2.0, ge=0, le=10_000)
    budget_gpu_minutes: float = Field(default=30.0, ge=0, le=100_000)
    auto_approve: bool = False


class DirectorSessionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=160)
    budget_usd: float | None = Field(default=None, ge=0, le=10_000)
    budget_gpu_minutes: float | None = Field(default=None, ge=0, le=100_000)
    auto_approve: bool | None = None
    archived: bool | None = None


class DirectorMessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=50_000)
    #: Library assets to show the Director with the message (selected assets).
    asset_ids: list[str] = Field(default_factory=list, max_length=8)


class DirectorApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool
    note: str | None = Field(default=None, max_length=500)


class DirectorAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: list[Answer] = Field(default_factory=list, max_length=5)
    #: Skip every question (the Director decides).
    skip: bool = False


class DirectorPart(BaseModel):
    type: Literal["text", "reasoning", "skill", "image", "tool_call", "tool_result"]
    text: str | None = None
    asset_id: str | None = None
    call_id: str | None = None
    name: str | None = None
    arguments: dict[str, Any] | None = None
    content: str | None = None
    is_error: bool | None = None


class DirectorCallOut(BaseModel):
    id: str
    call_id: str
    name: str
    permission: Literal["read", "write", "spend"]
    status: CallStatus
    arguments: dict[str, Any]
    result: dict[str, Any] | None
    error: str | None
    images: list[str]
    estimate: SpendEstimate | None
    cost_usd: float
    gpu_seconds: float
    created_at: datetime
    finished_at: datetime | None


class DirectorTokens(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class DirectorMessageOut(BaseModel):
    id: str
    seq: int
    role: Literal["user", "assistant"]
    kind: Literal["user", "assistant", "results", "notice"]
    parts: list[DirectorPart]
    model: str | None
    stop_reason: str | None
    usage: DirectorTokens | None
    cost_usd: float | None
    tool_calls: list[DirectorCallOut]
    created_at: datetime


class DirectorUsage(BaseModel):
    tokens: DirectorTokens
    #: Estimated US$ for the language model's tokens.
    llm_cost_usd: float
    #: Approved spend: hosted generations (US$) and local GPU time.
    generation_cost_usd: float
    gpu_seconds: float
    budget_usd: float
    budget_gpu_minutes: float
    remaining_usd: float
    remaining_gpu_minutes: float


class DirectorSessionOut(BaseModel):
    id: str
    project_id: str | None
    title: str
    model: str
    #: The model that answers ("provider/model"), or None when none is connected.
    effective_model: str | None
    status: SessionStatus
    error: str | None
    budget_usd: float
    budget_gpu_minutes: float
    auto_approve: bool
    usage: DirectorUsage
    #: Approvals and questions waiting for the user.
    waiting: int
    archived: bool
    created_at: datetime
    updated_at: datetime


class DirectorSessionDetail(DirectorSessionOut):
    summary: str
    messages: list[DirectorMessageOut]
