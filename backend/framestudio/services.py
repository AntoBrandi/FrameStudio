"""The long-lived objects one backend process owns, passed to routes and jobs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from framestudio.config import Config
from framestudio.db.session import Database
from framestudio.events import EventBus
from framestudio.paths import DataPaths
from framestudio.security import AccessPolicy
from framestudio.settings import SettingsStore

if TYPE_CHECKING:
    from framestudio.catalog import Catalog
    from framestudio.connections.service import Connections
    from framestudio.director.runtime import Director
    from framestudio.engines.base import Engine, GpuLane
    from framestudio.hardware.service import HardwareService
    from framestudio.jobs.queue import JobQueue
    from framestudio.llm.base import LLMProvider
    from framestudio.llm.registry import LLMRegistry
    from framestudio.local_models import LocalCatalog
    from framestudio.local_models.library import ModelLibrary
    from framestudio.local_models.timings import Timings
    from framestudio.media.store import MediaStore
    from framestudio.net import OutboundPolicy
    from framestudio.providers.base import GenerationProvider
    from framestudio.usage import UsageLedger
    from framestudio.vault import SecretVault


@dataclass
class Services:
    config: Config
    paths: DataPaths
    db: Database
    settings: SettingsStore
    events: EventBus
    policy: AccessPolicy
    bind_host: str
    media: MediaStore
    jobs: JobQueue = field(init=False)
    catalog: Catalog = field(init=False)
    vault: SecretVault = field(init=False)
    usage: UsageLedger = field(init=False)
    connections: Connections = field(init=False)
    outbound: OutboundPolicy = field(init=False)
    llm_registry: LLMRegistry = field(init=False)
    hardware: HardwareService = field(init=False)
    #: Who holds the GPU, and the local engines (M3.3).
    gpu: GpuLane = field(default_factory=lambda: _gpu_lane())
    engines: dict[str, Engine] = field(default_factory=dict)
    #: Local models (M3.2) and the library that installs them (M3.4).
    local_catalog: LocalCatalog = field(init=False)
    model_library: ModelLibrary = field(init=False)
    #: Measured timings of local models: verified-on badges and estimates (M3.7).
    timings: Timings = field(init=False)
    #: The AI Director's sessions and loop (M6.2).
    director: Director = field(init=False)
    providers: dict[str, GenerationProvider] = field(default_factory=dict)
    llms: dict[str, LLMProvider] = field(default_factory=dict)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    #: Remote access as it was when this process started (changes need a restart).
    remote_access_at_start: bool = False


def _gpu_lane() -> GpuLane:
    from framestudio.engines.base import GpuLane

    return GpuLane()
