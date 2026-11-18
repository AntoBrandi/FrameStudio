"""M3.5: first-run setup. The setup state (a fresh data folder opens the
wizard; an existing library or FRAMESTUDIO_SKIP_SETUP does not) and "apply"
(the engine, then the chosen variants, as download jobs)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.db.models import Asset, Setting
from framestudio.settings import SettingsStore

from .conftest import AUTH, BASE_URL, TOKEN, wait_until


def _app(tmp_path: Path, **config: Any) -> TestClient:
    settings = {"data_dir": tmp_path / "data", "token": TOKEN, "ui_dist": tmp_path / "ui", **config}
    return TestClient(create_app(Config(**settings)), base_url=BASE_URL, headers=AUTH)


def test_a_fresh_data_folder_opens_setup(tmp_path: Path) -> None:
    with _app(tmp_path) as client:
        assert client.get("/api/settings").json()["setup"] == "pending"
        assert client.patch("/api/settings", json={"setup": "skipped"}).json()["setup"] == "skipped"
    with _app(tmp_path) as client:  # decided once: a restart keeps it
        assert client.get("/api/settings").json()["setup"] == "skipped"


def test_skip_setup_and_existing_libraries_start_done(tmp_path: Path) -> None:
    with _app(tmp_path / "a", skip_setup=True) as client:
        assert client.get("/api/settings").json()["setup"] == "done"
    # An installation from before M3.5: it has assets, no setup row.
    with _app(tmp_path / "b") as client:
        services = client.app.state.services  # type: ignore[attr-defined]
        with services.db.session() as session:
            session.add(Asset(kind="image", sha256="0" * 64, path="x.png", mime="image/png",
                              width=1, height=1, size_bytes=1))  # fmt: skip
            session.delete(session.get(Setting, "setup"))
        SettingsStore(services.db).settle_setup(skip=False)
        assert SettingsStore(services.db).get().setup == "done"


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("FRAMESTUDIO_FAKE_COMFY_INSTALL_SECONDS", "0.01")
    with _app(
        tmp_path, fake_providers=True, fake_hw="desktop-rtx4060-8gb", fake_hf_delay=0
    ) as client:
        yield client


def test_apply_installs_the_engine_then_the_chosen_variants(demo: TestClient) -> None:
    body = {"packs": ["image-starter"], "variants": {"z-image-turbo": "test-tiny"}}
    applied = demo.post("/api/setup/apply", json=body)
    assert applied.status_code == 200, applied.text
    out = applied.json()
    [engine] = out["engines"]  # the 8 GB desktop runs Z-Image on ComfyUI
    assert engine["id"] == "comfyui" and engine["install_job_id"]
    [install] = out["installs"]
    assert (install["model_id"], install["variant_id"]) == ("z-image-turbo", "test-tiny")
    assert out["bytes"] == install["bytes_total"]  # the stand-in engine has nothing to download

    def ready() -> bool:
        engine = next(e for e in demo.get("/api/engines").json() if e["id"] == "comfyui")
        installs = demo.get("/api/local-models/installs").json()
        return engine["status"] == "installed" and installs[0]["status"] == "installed"

    wait_until(ready, timeout=30)
    again = demo.post("/api/setup/apply", json=body).json()  # nothing new to fetch
    assert again["bytes"] == 0 and again["installs"][0]["id"] == install["id"]
    model = next(m for m in demo.get("/api/models").json() if m["id"] == "z-image-turbo")
    assert model["available"] is True  # Auto can route the first image to it
    route = demo.get("/api/route", params={"mode": "image"}).json()
    assert route["model"] == "z-image-turbo"


def test_apply_checks_what_it_is_given(demo: TestClient) -> None:
    assert demo.post("/api/setup/apply", json={"packs": ["nope"]}).status_code == 404
    bad = {"packs": ["image-starter"], "variants": {"z-image-turbo": "q2"}}
    assert demo.post("/api/setup/apply", json=bad).status_code == 422
    nothing = demo.post("/api/setup/apply", json={"packs": []}).json()
    assert nothing == {"installs": [], "engines": [], "bytes": 0}  # hosted only
    assert demo.get("/api/jobs").json() == []
    # The Offline Director pack installs llama.cpp and its model (M6.7).
    director = demo.post("/api/setup/apply", json={"packs": ["offline-director"]})
    assert director.status_code == 200, director.text
    body = director.json()
    assert [e["id"] for e in body["engines"]] == ["llamacpp"]
    assert [i["model_id"] for i in body["installs"]] in (["gemma-4-e4b"], ["qwen3-vl-4b"])


def test_apply_needs_licenses_accepted(tmp_path: Path) -> None:
    with _app(tmp_path, fake_providers=True, fake_hw="rtx4090-24gb") as client:
        refused = client.post("/api/setup/apply", json={"packs": ["video-drafts"]})
        assert refused.status_code == 409
        assert "LTX-2 Community License" in refused.json()["detail"]
        assert client.get("/api/jobs").json() == []  # nothing started
