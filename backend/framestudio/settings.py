"""Typed settings stored in SQLite, one row per field."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from framestudio.db.models import Asset, Setting
from framestudio.db.session import Database

#: A language model as "provider/model-id"; empty means automatic (or, for a
#: task, the default model).
ModelChoice = Annotated[str, Field(max_length=160, pattern=r"^$|^[a-z0-9-]+/[A-Za-z0-9._:/-]+$")]
#: "auto" or a hardware tier (``framestudio.hardware.TIERS``).
TierChoice = Literal[
    "auto", "cpu", "6gb", "8gb", "12gb", "16gb", "24gb", "32gb+",
    "apple-8gb", "apple-16gb", "apple-24gb", "apple-32gb", "apple-48gb", "apple-64gb+",
]  # fmt: skip
#: First-run setup (M3.5): the wizard is open until it is skipped or done.
SetupState = Literal["pending", "skipped", "done"]
PlacementChoice = Literal["auto", "cpu", "gpu"]


class AppSettings(BaseModel):
    """Every user-changeable setting with its default."""

    # Responses always carry every field, so the schema marks them required.
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)

    theme: Literal["dark", "light", "system"] = "dark"
    language: str = Field(default="en", min_length=2, max_length=16)
    #: Listen on all interfaces (behind the same token). Applies after a restart.
    remote_access: bool = False
    #: Notify when a job finishes while the window is in the background.
    notify_on_job_finish: bool = True
    #: Mock engine knobs (test double that ships with the product, D8).
    mock_latency_seconds: float = Field(default=2.0, ge=0, le=120)
    mock_failure_rate: float = Field(default=0.0, ge=0, le=1)
    #: Language models (framestudio.llm.registry).
    llm_default: ModelChoice = ""
    llm_prompt_help: ModelChoice = ""
    llm_captions: ModelChoice = ""
    llm_director: ModelChoice = ""
    #: Where a language model on this computer runs (M6.7): "auto" follows
    #: the tier (the CPU on small GPUs, so pictures keep the GPU).
    llm_placement: PlacementChoice = "auto"
    #: Describe new images outside projects with the captions model (M2.6).
    describe_library: bool = False
    #: The hardware tier local models are chosen for (M3.1): "auto" uses the
    #: detected one.
    hardware_tier: TierChoice = "auto"
    #: First-run setup (M3.5): the wizard opens while it is pending.
    setup: SetupState = "pending"


class AppSettingsPatch(BaseModel):
    """Partial update: omitted fields keep their current value."""

    model_config = ConfigDict(extra="forbid")

    theme: Literal["dark", "light", "system"] | None = None
    language: str | None = Field(default=None, min_length=2, max_length=16)
    remote_access: bool | None = None
    notify_on_job_finish: bool | None = None
    mock_latency_seconds: float | None = Field(default=None, ge=0, le=120)
    mock_failure_rate: float | None = Field(default=None, ge=0, le=1)
    llm_default: ModelChoice | None = None
    llm_prompt_help: ModelChoice | None = None
    llm_captions: ModelChoice | None = None
    llm_director: ModelChoice | None = None
    llm_placement: PlacementChoice | None = None
    describe_library: bool | None = None
    hardware_tier: TierChoice | None = None
    setup: SetupState | None = None


class SettingsStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self) -> AppSettings:
        with self._db.session() as session:
            rows = session.scalars(select(Setting)).all()
        stored: dict[str, Any] = {
            row.key: row.value for row in rows if row.key in AppSettings.model_fields
        }
        defaults = AppSettings().model_dump()
        merged = {**defaults, **stored}
        try:
            return AppSettings.model_validate(merged)
        except ValueError:
            # A stored value no longer validates (e.g. a narrowed enum): drop
            # stored values one by one rather than refusing to start.
            valid = dict(defaults)
            for key, value in stored.items():
                try:
                    AppSettings.model_validate({**valid, key: value})
                except ValueError:
                    continue
                valid[key] = value
            return AppSettings.model_validate(valid)

    def settle_setup(self, *, skip: bool) -> None:
        """Decide the first-run state once (M3.5): done when told to skip it or
        when the library already holds something (an existing installation),
        else pending, so a fresh data folder opens the wizard."""
        with self._db.session() as session:
            if session.get(Setting, "setup") is not None:
                return
            used = skip or session.scalar(select(Asset.id).limit(1)) is not None
            session.add(Setting(key="setup", value="done" if used else "pending"))

    def update(self, patch: AppSettingsPatch) -> AppSettings:
        changes = patch.model_dump(exclude_unset=True)
        changes = {k: v for k, v in changes.items() if v is not None}
        merged = AppSettings.model_validate({**self.get().model_dump(), **changes})
        with self._db.session() as session:
            for key in changes:
                row = session.get(Setting, key)
                value = getattr(merged, key)
                if row is None:
                    session.add(Setting(key=key, value=value))
                else:
                    row.value = value
        return merged
