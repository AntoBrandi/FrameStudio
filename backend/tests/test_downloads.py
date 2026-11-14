"""M3.4: the model library. Install, pause, resume, verify and delete a
variant; an interrupted download resumes; checksum mismatches and a full
disk fail cleanly; gated models need a token and an accepted license; shared
files download once. All against the fake Hugging Face (range requests,
dropped connections, a storage host the token must never reach)."""

from __future__ import annotations

import errno
import hashlib
import itertools
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.connections.fake import fake_provider_transport
from framestudio.local_models import download as dl
from framestudio.local_models import library as lib
from framestudio.local_models import local_catalog
from framestudio.local_models.download import load_done, plan, resolve_url
from framestudio.local_models.fake_hf import STORAGE, FakeHuggingFace
from framestudio.local_models.library import local_names

from .conftest import AUTH, BASE_URL

CATALOG = local_catalog(test=True)
MIB = 1024 * 1024
TOKEN = "fs-test-ok-hf-0123456789"


@pytest.fixture
def hub() -> FakeHuggingFace:
    return FakeHuggingFace.for_catalog(CATALOG)


def make_client(config: Config, hub: FakeHuggingFace) -> TestClient:
    app = create_app(config, http_transport=fake_provider_transport(hub), local_catalog=CATALOG)
    return TestClient(app, base_url=BASE_URL, headers=AUTH)


@pytest.fixture
def api(config: Config, hub: FakeHuggingFace) -> Iterator[TestClient]:
    with make_client(config, hub) as client:
        yield client


def install(client: TestClient, model: str, variant: str, **body: Any) -> dict[str, Any]:
    response = client.post(f"/api/local-models/{model}/variants/{variant}/install", json=body)
    assert response.status_code == 202, response.text
    return response.json()  # type: ignore[no-any-return]


def wait_for(
    client: TestClient, install_id: str, *states: str, timeout: float = 30
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = next(
            i for i in client.get("/api/local-models/installs").json() if i["id"] == install_id
        )
        if current["status"] in states:
            return current  # type: ignore[no-any-return]
        time.sleep(0.02)
    raise AssertionError(f"install never reached {states}: {current}")


def on_disk(config: Config, file_id: str) -> Path:
    return config.data_dir / "models" / local_names(CATALOG)[file_id]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_install_verify_and_delete_a_variant(
    api: TestClient, config: Config, hub: FakeHuggingFace
) -> None:
    started = install(api, "test-tiny", "small")
    assert started["status"] in ("queued", "downloading")
    assert started["bytes_total"] == 30 * MIB
    done = wait_for(api, started["id"], "installed")
    assert done["bytes_done"] == done["bytes_total"] and done["verified_at"]
    for file_id in ("test-tiny-small", "test-tiny-encoder"):
        path = on_disk(config, file_id)
        assert sha(path) == CATALOG.files[file_id].sha256
        assert not path.with_name(path.name + ".part").exists()
    assert on_disk(config, "test-tiny-small").parent.name == "diffusion_models"
    # Ranges over several connections, every one to the storage host.
    ranges = [r for r in hub.requests if r.host == STORAGE and r.range]
    assert len(ranges) >= 6
    # Starting a download switched on the Hugging Face connection (no key needed).
    hf = next(c for c in api.get("/api/connections").json() if c["provider"] == "huggingface")
    assert hf["enabled"] and hf["key_hint"] is None
    model = next(m for m in api.get("/api/local-models").json() if m["model_id"] == "test-tiny")
    assert model["installs"]["small"]["status"] == "installed" and model["license_accepted"]

    # Installing again is a no-op; verify checks the files once more.
    assert install(api, "test-tiny", "small")["id"] == started["id"]
    assert (
        api.post(f"/api/local-models/installs/{started['id']}/verify").json()["status"]
        == "verifying"
    )
    assert wait_for(api, started["id"], "installed")["verified_at"] >= done["verified_at"]

    assert api.delete(f"/api/local-models/installs/{started['id']}").status_code == 204
    assert not on_disk(config, "test-tiny-small").exists()
    assert not on_disk(config, "test-tiny-encoder").exists()
    assert api.get("/api/local-models/installs").json() == []


def test_dropped_connections_are_retried(
    api: TestClient, config: Config, hub: FakeHuggingFace
) -> None:
    hub.drops["tiny-large.gguf"] = 3
    hub.busy["tiny-large.gguf"] = 1
    started = install(api, "test-tiny", "large")
    assert wait_for(api, started["id"], "installed")
    assert sha(on_disk(config, "test-tiny-large")) == CATALOG.files["test-tiny-large"].sha256
    assert hub.drops["tiny-large.gguf"] == 0


def test_pause_and_resume_continue_where_they_stopped(
    api: TestClient, config: Config, hub: FakeHuggingFace, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub.delay = 0.05  # 5 MiB ranges take a second each, two at a time
    monkeypatch.setattr(dl, "CONNECTIONS", 2)
    started = install(api, "test-tiny", "large")
    deadline = time.monotonic() + 20
    part = on_disk(config, "test-tiny-large").with_name("tiny-large.gguf.part")
    while not load_done(part, 40 * MIB) and time.monotonic() < deadline:
        time.sleep(0.05)
    paused = api.post(f"/api/local-models/installs/{started['id']}/pause").json()
    assert paused["status"] == "paused"
    finished = load_done(part, 40 * MIB)
    assert finished and paused["bytes_done"] >= sum(e - s + 1 for s, e in finished)
    asked_before = len(hub.requests)

    hub.delay = 0
    resumed = api.post(f"/api/local-models/installs/{started['id']}/resume").json()
    assert resumed["status"] in ("queued", "downloading")
    assert wait_for(api, started["id"], "installed")["bytes_done"] == 46 * MIB
    later = {
        r.range
        for r in hub.requests[asked_before:]
        if r.path.endswith("tiny-large.gguf") and r.range
    }
    assert later and not later & {f"bytes={s}-{e}" for s, e in finished}
    assert sha(on_disk(config, "test-tiny-large")) == CATALOG.files["test-tiny-large"].sha256


def test_a_restart_leaves_a_download_paused(config: Config, hub: FakeHuggingFace) -> None:
    hub.delay = 0.05
    with make_client(config, hub) as first:
        started = install(first, "test-tiny", "large")
        wait_for(first, started["id"], "downloading")
        time.sleep(0.5)
    hub.delay = 0
    with make_client(config, hub) as second:
        assert wait_for(second, started["id"], "paused")
        second.post(f"/api/local-models/installs/{started['id']}/resume")
        assert wait_for(second, started["id"], "installed")


def test_a_corrupt_download_fails_and_can_be_retried(
    api: TestClient, config: Config, hub: FakeHuggingFace
) -> None:
    hub.corrupt.add("tiny-small.gguf")
    started = install(api, "test-tiny", "small")
    failed = wait_for(api, started["id"], "failed")
    assert failed["error_code"] == "checksum" and "corrupt" in failed["error_message"]
    weights = on_disk(config, "test-tiny-small")
    assert not weights.exists() and not weights.with_name(weights.name + ".part").exists()
    hub.corrupt.clear()
    api.post(f"/api/local-models/installs/{started['id']}/resume")
    assert wait_for(api, started["id"], "installed")


def test_a_full_disk(api: TestClient, config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    class Usage:
        free = 1 * 1024**3

    monkeypatch.setattr(lib.shutil, "disk_usage", lambda _path: Usage)
    refused = api.post("/api/local-models/test-tiny/variants/small/install", json={})
    assert refused.status_code == 507 and "Not enough disk space" in refused.json()["detail"]
    monkeypatch.undo()

    # Running out of space while writing: the job fails and keeps what arrived.
    async def no_space(*args: Any, **kwargs: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(dl, "_ranges", no_space)
    started = install(api, "test-tiny", "small")
    failed = wait_for(api, started["id"], "failed")
    assert failed["error_code"] == "disk_full" and "free some space" in failed["error_message"]


def test_gated_models_need_a_license_and_a_token(api: TestClient, hub: FakeHuggingFace) -> None:
    refused = api.post("/api/local-models/test-gated/variants/default/install", json={})
    assert refused.status_code == 409 and "Accept the Test license" in refused.json()["detail"]
    started = install(api, "test-gated", "default", accept_license=True)
    failed = wait_for(api, started["id"], "failed")
    assert failed["error_code"] == "auth" and "add a token" in failed["error_message"]
    model = next(m for m in api.get("/api/local-models").json() if m["model_id"] == "test-gated")
    assert model["license_accepted"]

    saved = api.put("/api/connections/huggingface", json={"api_key": TOKEN})
    assert saved.status_code == 200, saved.text
    assert saved.json()["key_hint"] == "…6789"
    hub.requests.clear()
    api.post(f"/api/local-models/installs/{started['id']}/resume")
    assert wait_for(api, started["id"], "installed")
    # The token went to huggingface.co, never to the storage host it redirects to.
    assert any(r.host == "huggingface.co" and r.authorized for r in hub.requests)
    assert not any(r.host == STORAGE and r.authorized for r in hub.requests)


def test_shared_files_download_once_and_stay_while_used(
    api: TestClient, config: Config, hub: FakeHuggingFace
) -> None:
    small = install(api, "test-tiny", "small")
    wait_for(api, small["id"], "installed")
    large = install(api, "test-tiny", "large")
    assert large["bytes_done"] == 6 * MIB  # the encoder is already here
    wait_for(api, large["id"], "installed")
    encoder_fetches = [
        r
        for r in hub.requests
        if r.path.endswith("tiny-encoder.safetensors") and r.method == "HEAD"
    ]
    assert len(encoder_fetches) == 2  # hub and storage, once
    api.delete(f"/api/local-models/installs/{small['id']}")
    assert on_disk(config, "test-tiny-encoder").exists()
    assert not on_disk(config, "test-tiny-small").exists()
    api.delete(f"/api/local-models/installs/{large['id']}")
    assert not on_disk(config, "test-tiny-encoder").exists()


def test_verify_finds_changed_files(api: TestClient, config: Config) -> None:
    started = install(api, "test-tiny", "small")
    wait_for(api, started["id"], "installed")
    weights = on_disk(config, "test-tiny-small")
    data = bytearray(weights.read_bytes())
    data[1000] ^= 0xFF
    weights.write_bytes(bytes(data))
    api.post(f"/api/local-models/installs/{started['id']}/verify")
    failed = wait_for(api, started["id"], "failed")
    assert failed["error_code"] == "changed" and "tiny-small.gguf" in failed["error_message"]
    api.post(f"/api/local-models/installs/{started['id']}/resume")
    assert wait_for(api, started["id"], "installed")
    assert sha(weights) == CATALOG.files["test-tiny-small"].sha256


def test_a_connection_turned_off_blocks_downloads(api: TestClient) -> None:
    started = install(api, "test-tiny", "small")
    wait_for(api, started["id"], "installed")
    assert api.put("/api/connections/huggingface", json={"enabled": False}).status_code == 200
    refused = api.post("/api/local-models/test-tiny/variants/large/install", json={})
    assert refused.status_code == 409 and "turned off" in refused.json()["detail"]
    assert api.post("/api/local-models/nope/variants/x/install", json={}).status_code == 404


def test_ranges_names_and_urls() -> None:
    for size in (1, 4 * MIB, 40 * MIB + 7, 13_580_000_000):
        ranges = plan(size)
        assert ranges[0][0] == 0 and ranges[-1][1] == size - 1
        assert all(b[0] == a[1] + 1 for a, b in itertools.pairwise(ranges))
    names = local_names(local_catalog())
    assert len(set(names.values())) == len(names)  # two flux2-vae.safetensors files
    assert names["flux2-klein-vae"] == "vae/flux2-klein-vae.safetensors"
    assert names["zimage-turbo-q4km"] == "diffusion_models/z-image-turbo-Q4_K_M.gguf"
    entry = local_catalog().files["zimage-vae"]
    assert resolve_url(entry.repo, entry.revision, entry.path) == (
        f"https://huggingface.co/Comfy-Org/Z-Image-Turbo/resolve/{entry.revision}"
        "/split_files/vae/ae.safetensors"
    )
