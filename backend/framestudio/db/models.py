"""ORM models. Every schema change ships with an Alembic migration and an
upgrade test (definition of done, every step)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from framestudio.db.base import Base, UTCDateTime, utcnow


def new_id() -> str:
    return uuid.uuid4().hex


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(64))
    lane: Mapped[str] = mapped_column(String(16))
    #: queued | submitting | running | succeeded | failed | cancelled | interrupted
    state: Mapped[str] = mapped_column(String(16), default="queued")
    title: Mapped[str] = mapped_column(String(200), default="")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    #: Remote task handle, stored before the first poll so a restart resumes
    #: polling instead of submitting (and paying for) the task again.
    provider_task_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_jobs_state_lane_created", "state", "lane", "created_at"),)


class Generation(Base):
    __tablename__ = "generations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    batch_id: Mapped[str] = mapped_column(String(32), index=True)
    batch_index: Mapped[int] = mapped_column(Integer, default=0)
    mode: Mapped[str] = mapped_column(String(16))  # image | video
    model_id: Mapped[str] = mapped_column(String(128))
    variant: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider: Mapped[str] = mapped_column(String(64))
    prompt: Mapped[str] = mapped_column(Text, default="")
    #: The prompt as tokens (M4.3); ``prompt`` is its plain-text rendering.
    prompt_tokens: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    #: What the model was given (M4.4): the prompt it saw, the pictures with
    #: their labels and the element versions (``references.Resolved``).
    resolved: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    #: The cinema controls (M5.1): a ``cinema.ShotSpec``.
    shot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    #: An element that gets the result as a picture (M4.6 element generators),
    #: and the role it gets there.
    attach_element_id: Mapped[str | None] = mapped_column(
        ForeignKey("elements.id", ondelete="SET NULL"), nullable=True
    )
    attach_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: The planned shot this belongs to (M5.7), as a keyframe or as its clip.
    shot_id: Mapped[str | None] = mapped_column(
        ForeignKey("shots.id", ondelete="SET NULL", use_alter=True), nullable=True, index=True
    )
    shot_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    #: Library assets given to the model as references (M2.5), in order.
    reference_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    #: Image to video (M2.8): the first frame, and optionally the last.
    start_frame_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    end_frame_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: queued | running | succeeded | failed | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    job_id: Mapped[str | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    parent_asset_id: Mapped[str | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    #: Where the result lands (M1): a project and/or a folder, or the global library.
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    folder_id: Mapped[str | None] = mapped_column(
        ForeignKey("folders.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class Asset(Base):
    __tablename__ = "assets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(16))  # image | video | audio
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    #: Path relative to the media directory, always with forward slashes.
    path: Mapped[str] = mapped_column(String(300))
    mime: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    has_audio: Mapped[bool | None] = mapped_column(nullable=True)
    video_codec: Mapped[str | None] = mapped_column(String(32), nullable=True)
    audio_codec: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: Derived files (relative to the media directory): WebP thumbnail, video
    #: poster, short muted hover preview.
    thumb_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    poster_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    preview_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    #: uploaded | generated
    provenance: Mapped[str] = mapped_column(
        String(16), default="generated", server_default="generated"
    )
    original_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_generation_id: Mapped[str | None] = mapped_column(
        ForeignKey("generations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    folder_id: Mapped[str | None] = mapped_column(
        ForeignKey("folders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    favorite: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    last_viewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_downloaded_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    __table_args__ = (Index("ix_assets_deleted_created", "deleted_at", "created_at"),)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120))
    #: Names exported folders; unique, stable across renames unless changed.
    slug: Mapped[str] = mapped_column(String(140), unique=True)
    description: Mapped[str] = mapped_column(String(140), default="", server_default="")
    cover_asset_id: Mapped[str | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    brief: Mapped[str] = mapped_column(Text, default="", server_default="")
    #: Describe new images with the captions model (M2.6); sends them to it.
    describe_images: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class Folder(Base):
    __tablename__ = "folders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    #: ``None`` for folders in the global library.
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    #: Reserved for nesting later; unused in M1.
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("folders.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(80))
    color: Mapped[str] = mapped_column(String(16), default="tungsten")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Connection(Base):
    """A hosted provider you connected. Holds where its key is stored, never
    the key itself (framestudio.vault)."""

    __tablename__ = "connections"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    #: Name of the key in the store, and which store (keyring | file | memory).
    secret_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    secret_backend: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: The key's last four characters, to tell keys apart.
    key_hint: Mapped[str | None] = mapped_column(String(8), nullable=True)
    #: ok | refused | unreachable | unchecked | missing
    status: Mapped[str] = mapped_column(String(16), default="unchecked")
    status_message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    validated_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    monthly_cap_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class UsageRecord(Base):
    """One billable request to a hosted provider: what it used and what it cost
    (estimated). Kept when the generation or connection is deleted."""

    __tablename__ = "usage"
    __table_args__ = (Index("ix_usage_provider_month", "provider", "month"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(120), default="")
    #: composer | director | enhance | describe | ...
    source: Mapped[str] = mapped_column(String(32), default="composer")
    #: Calendar month in UTC, YYYY-MM; caps are monthly.
    month: Mapped[str] = mapped_column(String(7))
    requests: Mapped[int] = mapped_column(Integer, default=1)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    images: Mapped[int] = mapped_column(Integer, default=0)
    video_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    generation_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ElementFolder(Base):
    """A folder of elements (M4.1), separate from asset folders."""

    __tablename__ = "element_folders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    #: ``None`` for global element folders.
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    color: Mapped[str] = mapped_column(String(16), default="tungsten")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Element(Base):
    """A character, location or prop referenced by @handle (M4)."""

    __tablename__ = "elements"
    __table_args__ = (Index("ux_elements_scope_handle", "scope_key", "handle", unique=True),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    #: ``None`` for global elements; project elements go with their project.
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    #: The project id, or "global": handles are unique per scope.
    scope_key: Mapped[str] = mapped_column(String(32))
    folder_id: Mapped[str | None] = mapped_column(
        ForeignKey("element_folders.id", ondelete="SET NULL"), nullable=True
    )
    handle: Mapped[str] = mapped_column(String(64))
    #: character | location | prop | auto
    category: Mapped[str] = mapped_column(String(16), default="auto")
    name: Mapped[str] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer, default=1)
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    #: draft | ready
    status: Mapped[str] = mapped_column(String(16), default="draft")
    properties: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ElementMedia(Base):
    """A picture or clip of an element; the first by position is primary."""

    __tablename__ = "element_media"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    element_id: Mapped[str] = mapped_column(
        ForeignKey("elements.id", ondelete="CASCADE"), index=True
    )
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)
    #: primary | angle | sheet | turntable (M4.6 adds generated roles)
    role: Mapped[str] = mapped_column(String(16), default="angle")
    position: Mapped[int] = mapped_column(Integer, default=0)


class ElementUse(Base):
    """A generation that referenced an element ("Used in")."""

    __tablename__ = "element_uses"

    element_id: Mapped[str] = mapped_column(
        ForeignKey("elements.id", ondelete="CASCADE"), primary_key=True
    )
    generation_id: Mapped[str] = mapped_column(
        ForeignKey("generations.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Preset(Base):
    """A saved palette (M5.4) or lighting rig (M5.5); built-in choices live
    in ``cinema/vocab.yaml``."""

    __tablename__ = "presets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    #: palette | lighting
    kind: Mapped[str] = mapped_column(String(16), index=True)
    name: Mapped[str] = mapped_column(String(80))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    #: The picture it was made from, if any.
    preview_asset_id: Mapped[str | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Scene(Base):
    """A scene of a project's storyboard (M6.1): shots in order under a title.
    Written by the shot list tool; shown and played by the storyboard (M6.5)."""

    __tablename__ = "scenes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(120), default="")
    #: Where and when, and what happens: the shot list's scene heading.
    summary: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Shot(Base):
    """A planned shot (M5.7): keyframe stills first, then clips animated from
    the approved one with the same prompt and cinema controls. Not to be
    confused with ``Generation.shot``, the ShotSpec a generation was made
    with; this is the plan that ties a shot's keyframes and clips together
    (the storyboard of M6.5 orders them into scenes)."""

    __tablename__ = "shots"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    folder_id: Mapped[str | None] = mapped_column(
        ForeignKey("folders.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(120), default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    prompt_tokens: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    #: The cinema controls (a ``cinema.ShotSpec``), shared by keyframes and clips.
    spec: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    video_model: Mapped[str] = mapped_column(String(128))
    video_params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    keyframe_model: Mapped[str] = mapped_column(String(128))
    keyframe_params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    #: The approved keyframe (the clip's first frame) and an optional last frame.
    keyframe_id: Mapped[str | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    end_frame_id: Mapped[str | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    #: The clip (generation id) this shot continues from, when it extends one.
    continues_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: Its place in the project's storyboard (M6.1): a scene and an order in
    #: it. Shots made outside a shot list have no scene.
    scene_id: Mapped[str | None] = mapped_column(
        ForeignKey("scenes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    #: What the shot is for: action, dialogue, intent (the shot list's words).
    notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    #: Planned length of the clip in seconds, when the shot list gives one.
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: Continuity per clip: how closely its first and last frames match the
    #: keyframes, ``{generation_id: {"start": 0.97, "end": 0.95 | None}}``.
    checks: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ModelInstall(Base):
    """A local model variant being downloaded or installed (M3.4)."""

    __tablename__ = "model_installs"
    __table_args__ = (UniqueConstraint("model_id", "variant_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    model_id: Mapped[str] = mapped_column(String(80))
    variant_id: Mapped[str] = mapped_column(String(80))
    #: queued | downloading | paused | installed | failed
    status: Mapped[str] = mapped_column(String(16), default="queued")
    bytes_total: Mapped[int] = mapped_column(BigInteger, default=0)
    bytes_done: Mapped[int] = mapped_column(BigInteger, default=0)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    job_id: Mapped[str | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    installed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    #: When its files were last checked against their SHA-256.
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class ModelFileRow(Base):
    """A model file on disk, complete and checked (M3.4). Files are shared
    between variants (a text encoder, a VAE); one is deleted only when no
    installed variant uses it any more."""

    __tablename__ = "model_files"

    #: The file's id in the local catalog (files.yaml).
    file_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    #: Relative to the models folder.
    rel_path: Mapped[str] = mapped_column(String(400))
    bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class LicenseAcceptance(Base):
    """A license the user accepted before a download (M3.4)."""

    __tablename__ = "license_acceptances"

    license_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    accepted_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class DirectorSession(Base):
    """A Director conversation (M6.2): its model, budget and running totals.
    ``status`` drives the loop: idle (waiting for the user to write), running
    (a turn is in progress; resumed after a restart), waiting (a spend
    approval or a question is open), error (the model failed; retry)."""

    __tablename__ = "director_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(120), default="")
    #: "provider/model", or "" for the Director task's model in Settings.
    model: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(16), default="idle")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Spend allowed in this session: US dollars (hosted) and GPU minutes (local).
    budget_usd: Mapped[float] = mapped_column(Float, default=2.0)
    budget_gpu_minutes: Mapped[float] = mapped_column(Float, default=30.0)
    #: Approve spend tools without asking while they fit the budget.
    auto_approve: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: Compaction: a summary standing in for messages up to ``summary_seq``.
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    summary_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class DirectorMessage(Base):
    """One message of a session. ``parts`` hold text, images (by asset id),
    tool calls and tool results; ``native`` the provider's raw reply,
    replayed unchanged to that provider."""

    __tablename__ = "director_messages"
    __table_args__ = (UniqueConstraint("session_id", "seq"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("director_sessions.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(16))
    #: user (typed), assistant, results (tool results), notice (shown, not sent).
    kind: Mapped[str] = mapped_column(String(16))
    parts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    native: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    #: The model that wrote it, its stop reason, token usage and estimated cost.
    model: Mapped[str | None] = mapped_column(String(160), nullable=True)
    stop_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    usage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class DirectorToolCall(Base):
    """A tool call the Director made, through approval to its result."""

    __tablename__ = "director_tool_calls"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("director_sessions.id", ondelete="CASCADE"), index=True
    )
    message_id: Mapped[str] = mapped_column(
        ForeignKey("director_messages.id", ondelete="CASCADE"), index=True
    )
    #: The provider's id for the call (tool results answer it).
    call_id: Mapped[str] = mapped_column(String(128))
    position: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(64))
    arguments: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    permission: Mapped[str] = mapped_column(String(8))
    #: pending | approval | question | approved | running | done | error |
    #: denied | cancelled
    status: Mapped[str] = mapped_column(String(16), default="pending")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Pictures for the model (asset ids), e.g. from view_image.
    images: Mapped[list[str]] = mapped_column(JSON, default=list)
    #: What a spend call was expected to cost (a SpendEstimate), when asked.
    estimate: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    #: Counted against the session budget once approved.
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    gpu_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
