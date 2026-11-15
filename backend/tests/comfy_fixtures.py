"""Helpers for tests that run the local engines (M3.3, M3.8) against the
stand-ins of ComfyUI and stable-diffusion.cpp: engines marked installed, and
local model variants marked downloaded (empty files where every engine looks
for them, recorded as complete; no file is fetched and the stand-ins never
read their contents)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from framestudio.db.models import ModelFileRow, ModelInstall
from framestudio.engines.comfyui.engine import ComfyEngine
from framestudio.engines.sdcpp.engine import SdcppEngine
from framestudio.services import Services


def fake_engine(services: Services, root: Path | None = None) -> ComfyEngine:
    """A ComfyEngine that runs the stand-in, already installed."""
    engine = ComfyEngine(services, fake=True, root=root)
    engine.paths.root.mkdir(parents=True, exist_ok=True)
    engine.paths.manifest.write_text(
        json.dumps(
            {
                "engine": "comfyui",
                "fake": True,
                "comfyui": {"version": "v0.45.0", "repo": "Comfy-Org/ComfyUI", "commit": "fake"},
                "torch": None,
                "installed_at": time.time(),
                "bytes": 0,
            }
        ),
        encoding="utf-8",
    )
    return engine


def fake_sdcpp(services: Services, root: Path | None = None) -> SdcppEngine:
    """An SdcppEngine that runs the stand-in, already installed."""
    engine = SdcppEngine(services, fake=True, root=root)
    engine.paths.root.mkdir(parents=True, exist_ok=True)
    engine.paths.manifest.write_text(
        json.dumps({"engine": "sdcpp", "fake": True, "release": "master-1104-5dcfa79",
                    "backend": "cpu", "installed_at": time.time(), "bytes": 0}),
        encoding="utf-8",
    )  # fmt: skip
    return engine


def mark_installed(services: Services, model_id: str, variant_id: str) -> None:
    """Record a local model variant as downloaded, with (empty) files for
    every engine that runs it."""
    library = services.model_library
    variant = services.local_catalog.models[model_id].variants[variant_id]
    with services.db.session() as session:
        session.add(ModelInstall(model_id=model_id, variant_id=variant_id, status="installed"))
        for file_id in sorted(variant.all_files):
            path = library.path(file_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            if session.get(ModelFileRow, file_id) is None:
                entry = services.local_catalog.files[file_id]
                session.add(ModelFileRow(file_id=file_id, rel_path=library.names[file_id],
                                         bytes=entry.bytes, sha256=entry.sha256))  # fmt: skip
