"""Helpers for tests that run the local engine (M3.3) against the stand-in
ComfyUI: an engine marked installed, and local model variants marked
downloaded (no files are fetched; the stand-in never reads them)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from framestudio.db.models import ModelInstall
from framestudio.engines.comfyui.engine import ComfyEngine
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


def mark_installed(services: Services, model_id: str, variant_id: str) -> None:
    """Record a local model variant as downloaded."""
    with services.db.session() as session:
        session.add(ModelInstall(model_id=model_id, variant_id=variant_id, status="installed"))
