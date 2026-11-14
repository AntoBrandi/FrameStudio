"""M3.1: hardware profile and tiers. Every simulated machine resolves to the
tier it is meant for; detection reads NVIDIA, AMD, Intel and Apple machines
right and never raises; the setting overrides the tier."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import get_args

import pytest
import yaml
from fastapi.testclient import TestClient

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.hardware import (
    GPU,
    SIMULATED,
    TIERS,
    gpu_tier,
    simulated_profiles,
    tags_for,
    with_tier,
)
from framestudio.hardware import detect as hw
from framestudio.hardware.service import UnknownProfileError, load_simulated
from framestudio.settings import TierChoice

from .conftest import AUTH, BASE_URL

EXPECTED = {
    name: entry["expect"]
    for name, entry in yaml.safe_load(SIMULATED.read_text())["profiles"].items()
}


@pytest.mark.parametrize(("name", "tier"), sorted(EXPECTED.items()))
def test_every_simulated_machine_lands_in_its_tier(name: str, tier: str) -> None:
    profile = simulated_profiles()[name]
    assert profile.detected_tier == tier == profile.tier
    assert profile.tags[0] == tier
    assert profile.source == name


def test_the_profiles_cover_every_tier_and_accelerator() -> None:
    profiles = simulated_profiles().values()
    assert {p.detected_tier for p in profiles} == set(TIERS)
    assert {p.accelerator for p in profiles} == {"cuda", "rocm", "mps", "vulkan", "cpu"}
    assert set(get_args(TierChoice)) == {"auto", *TIERS}


@pytest.mark.parametrize(
    ("vram", "tier"),
    [(0, "cpu"), (4.0, "cpu"), (5.8, "6gb"), (6.0, "6gb"), (8.0, "8gb"), (10.0, "8gb"),
     (11.0, "12gb"), (12.0, "12gb"), (16.0, "16gb"), (20.0, "16gb"), (24.0, "24gb"),
     (31.5, "32gb+"), (80.0, "32gb+")],
)  # fmt: skip
def test_gpu_memory_to_tier(vram: float, tier: str) -> None:
    assert gpu_tier(vram) == tier


def test_tags_name_the_accelerator_family() -> None:
    assert tags_for("16gb", "cuda") == ["16gb"]
    assert tags_for("24gb", "rocm") == ["24gb", "rocm"]
    assert tags_for("16gb", "vulkan") == ["16gb", "vulkan"]
    assert tags_for("apple-32gb", "mps") == ["apple-32gb", "apple-unified"]
    assert tags_for("cpu", "rocm") == ["cpu"]


def test_profiles_explain_what_holds_them_back() -> None:
    old = simulated_profiles()["old-driver-rtx2070-8gb"]
    assert old.driver_ok is False and "older than 525.60.13" in old.notes[0]
    small = simulated_profiles()["gtx1650-4gb"]
    assert small.detected_tier == "cpu" and "less than the 6 GB" in small.notes[0]
    ada = simulated_profiles()["desktop-rtx4060-8gb"].gpu
    ampere = simulated_profiles()["laptop-rtx3060-6gb"].gpu
    assert ada and ada.fp8 and ampere and not ampere.fp8
    windows_floor = simulated_profiles()["rtx3060-12gb"]
    assert windows_floor.driver_ok is True  # 581.57 against Windows' 528.33


def test_the_tier_can_be_set_by_hand() -> None:
    laptop = simulated_profiles()["laptop-rtx3060-6gb"]
    bigger = with_tier(laptop, "8gb")
    assert (bigger.tier, bigger.detected_tier, bigger.tier_overridden) == ("8gb", "6gb", True)
    assert with_tier(laptop, "auto").tier == "6gb"
    rocm = with_tier(simulated_profiles()["rx7900xtx-rocm-24gb"], "16gb")
    assert rocm.tags == ["16gb", "rocm"]
    assert with_tier(rocm, "cpu").tags == ["cpu"]


# ------------------------------------------------------------ detection


NVIDIA_SMI = """\
NVIDIA GeForce RTX 3060 Laptop GPU, 6144, 595.99.02, 8.6
"""
TWO_CARDS = """\
NVIDIA GeForce RTX 3090, 24576, 580.95.05, 8.6
NVIDIA RTX A2000, 6138, 580.95.05, 8.6
"""


def test_nvidia_smi_rows() -> None:
    [gpu] = hw.parse_nvidia_smi(NVIDIA_SMI)
    assert gpu == GPU(
        vendor="nvidia",
        name="NVIDIA GeForce RTX 3060 Laptop GPU",
        vram_gb=6.0,
        compute_capability="8.6",
        fp8=False,
        driver="595.99.02",
    )
    assert [g.vram_gb for g in hw.parse_nvidia_smi(TWO_CARDS)] == [24.0, 6.0]
    [old] = hw.parse_nvidia_smi("Quadro K2200, 4096, 470.256.02\n")
    assert old.compute_capability is None and old.driver == "470.256.02"
    assert hw.parse_nvidia_smi("") == []


def fake_runner(answers: dict[str, tuple[int, str]]):  # type: ignore[no-untyped-def]
    calls: list[list[str]] = []

    def run(args: Sequence[str]) -> tuple[int, str]:
        calls.append(list(args))
        for needle, answer in answers.items():
            if needle in " ".join(args):
                return answer
        return -1, ""

    run.calls = calls  # type: ignore[attr-defined]
    return run


def test_old_drivers_without_compute_cap_are_still_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hw, "find_nvidia_smi", lambda: "nvidia-smi")
    runner = fake_runner(
        {
            "compute_cap": (0, 'Field "compute_cap" is not a valid field to query.\n'),
            "driver_version": (0, "GeForce GTX 1080, 8192, 470.256.02\n"),
        }
    )
    [gpu] = hw.nvidia_gpus(runner)
    assert gpu.name == "GeForce GTX 1080" and gpu.vram_gb == 8.0
    assert len(runner.calls) == 2  # type: ignore[attr-defined]


def make_card(drm: Path, card: str, vendor: str, address: str, **files: str) -> None:
    pci = drm.parent / "devices" / address
    pci.mkdir(parents=True)
    (pci / "vendor").write_text(vendor + "\n")
    for name, value in files.items():
        (pci / name).write_text(value + "\n")
    (drm / card).mkdir(parents=True)
    (drm / card / "device").symlink_to(pci)


def test_sysfs_inventory(tmp_path: Path) -> None:
    drm = tmp_path / "drm"
    make_card(drm, "card1", "0x10de", "0000:01:00.0")
    make_card(drm, "card2", "0x1002", "0000:05:00.0", mem_info_vram_total=str(512 * 1024**2))
    make_card(drm, "card3", "0x1002", "0000:03:00.0", mem_info_vram_total=str(24 * 1024**3),
              product_name="AMD Radeon RX 7900 XTX")  # fmt: skip
    make_card(drm, "card4", "0x8086", "0000:00:02.0")
    make_card(drm, "card5", "0x8086", "0000:04:00.0")
    (drm / "card1-DP-1").mkdir()
    (drm / "renderD128").mkdir()
    gpus = {g.name: g for g in hw.linux_gpus(drm)}
    assert gpus["NVIDIA GPU"].discrete
    assert gpus["AMD Radeon Graphics"].vram_gb == 0.5 and not gpus["AMD Radeon Graphics"].discrete
    assert gpus["AMD Radeon RX 7900 XTX"].vram_gb == 24.0
    assert gpus["AMD Radeon RX 7900 XTX"].discrete
    assert not gpus["Intel Graphics"].discrete  # the iGPU at 00:02.0
    assert gpus["Intel Arc GPU"].discrete
    assert hw.linux_gpus(tmp_path / "missing") == []


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(hw, "_os", lambda: ("linux", "Ubuntu 24.04"))
    monkeypatch.setattr(hw.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(hw, "ram_gb", lambda: 32.0)
    monkeypatch.setattr(hw, "is_wsl", lambda: False)
    monkeypatch.setattr(hw, "has_rocm", lambda: False)
    monkeypatch.setattr(hw, "has_vulkan", lambda: True)
    monkeypatch.setattr(hw, "find_nvidia_smi", lambda: None)
    monkeypatch.setattr(hw, "linux_gpus", lambda drm=None: [])
    return monkeypatch


IGPU = GPU(vendor="amd", name="AMD Radeon Graphics", vram_gb=0.5, discrete=False)
RADEON = GPU(vendor="amd", name="AMD Radeon RX 7800 XT", vram_gb=16.0)


def test_a_hybrid_laptop_uses_its_nvidia_card(linux: pytest.MonkeyPatch, tmp_path: Path) -> None:
    linux.setattr(hw, "find_nvidia_smi", lambda: "nvidia-smi")
    linux.setattr(
        hw, "linux_gpus", lambda drm=None: [GPU(vendor="nvidia", name="NVIDIA GPU"), IGPU]
    )
    profile = hw.detect(tmp_path, fake_runner({"compute_cap": (0, NVIDIA_SMI)}))
    assert profile.accelerator == "cuda" and profile.detected_tier == "6gb"
    assert profile.gpu and profile.gpu.name == "NVIDIA GeForce RTX 3060 Laptop GPU"
    assert [g.name for g in profile.gpus] == [profile.gpu.name, "AMD Radeon Graphics"]
    assert profile.driver_ok is True and profile.notes == []


def test_several_nvidia_cards_use_the_largest(linux: pytest.MonkeyPatch, tmp_path: Path) -> None:
    linux.setattr(hw, "find_nvidia_smi", lambda: "nvidia-smi")
    profile = hw.detect(tmp_path, fake_runner({"compute_cap": (0, TWO_CARDS)}))
    assert profile.gpu and profile.gpu.name == "NVIDIA GeForce RTX 3090"
    assert profile.detected_tier == "24gb" and "2 NVIDIA GPUs" in profile.notes[0]


def test_amd_cards_use_rocm_or_vulkan(linux: pytest.MonkeyPatch, tmp_path: Path) -> None:
    linux.setattr(hw, "linux_gpus", lambda drm=None: [IGPU, RADEON])
    vulkan = hw.detect(tmp_path, fake_runner({}))
    assert (vulkan.accelerator, vulkan.detected_tier, vulkan.tags) == (
        "vulkan",
        "16gb",
        ["16gb", "vulkan"],
    )
    assert "no ROCm" in vulkan.notes[0]
    linux.setattr(hw, "has_rocm", lambda: True)
    rocm = hw.detect(tmp_path, fake_runner({}))
    assert (rocm.accelerator, rocm.tags) == ("rocm", ["16gb", "rocm"])
    linux.setattr(hw, "has_rocm", lambda: False)
    linux.setattr(hw, "has_vulkan", lambda: False)
    stuck = hw.detect(tmp_path, fake_runner({}))
    assert (
        stuck.accelerator == "cpu" and stuck.gpu is None and "no ROCm or Vulkan" in stuck.notes[0]
    )


def test_no_gpu_is_a_cpu_machine(linux: pytest.MonkeyPatch, tmp_path: Path) -> None:
    linux.setattr(hw, "linux_gpus", lambda drm=None: [IGPU])
    profile = hw.detect(tmp_path, fake_runner({}))
    assert (profile.accelerator, profile.detected_tier, profile.gpu) == ("cpu", "cpu", None)
    assert profile.ram_gb == 32.0 and profile.disk_free_gb > 0


def test_apple_silicon_uses_unified_memory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(hw, "_os", lambda: ("macos", "macOS 26.1"))
    monkeypatch.setattr(hw.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(hw, "ram_gb", lambda: 36.0)
    monkeypatch.setattr(hw, "find_nvidia_smi", lambda: None)
    profile = hw.detect(tmp_path, fake_runner({"brand_string": (0, "Apple M3 Max\n")}))
    assert profile.accelerator == "mps" and profile.unified_memory and profile.vram_gb == 36.0
    assert profile.gpu and profile.gpu.name == "Apple M3 Max"
    assert profile.tags == ["apple-32gb", "apple-unified"]


def test_probes_never_raise() -> None:
    assert hw.run(["framestudio-no-such-probe"]) == (-1, "")
    assert hw.disk_free_gb(Path("/no/such/folder/at/all")) > 0  # its nearest existing parent


# ------------------------------------------------------------ the API


def test_the_api_reports_the_simulated_machine_and_its_override(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FRAMESTUDIO_FAKE_HW", "desktop-rtx4060-8gb")
    app = create_app(Config(data_dir=config.data_dir, token=config.token))
    with TestClient(app, base_url=BASE_URL, headers=AUTH) as client:
        report = client.get("/api/hardware").json()
        assert report["simulated"] is True and report["tiers"] == list(TIERS)
        profile = report["profile"]
        assert profile["gpu"]["name"] == "NVIDIA GeForce RTX 4060"
        assert (profile["tier"], profile["tier_overridden"]) == ("8gb", False)
        assert client.patch("/api/settings", json={"hardware_tier": "12gb"}).status_code == 200
        profile = client.get("/api/hardware").json()["profile"]
        assert (profile["tier"], profile["detected_tier"], profile["tier_overridden"]) == (
            "12gb",
            "8gb",
            True,
        )
        assert profile["tags"] == ["12gb"]
        assert client.patch("/api/settings", json={"hardware_tier": "huge"}).status_code == 422
        client.patch("/api/settings", json={"hardware_tier": "auto"})
        assert client.get("/api/hardware").json()["profile"]["tier"] == "8gb"
        assert client.get("/api/hardware", headers={"Authorization": ""}).status_code == 401


def test_unknown_or_exported_simulated_profiles(tmp_path: Path) -> None:
    with pytest.raises(UnknownProfileError, match="cpu-only"):
        load_simulated("no-such-machine")
    exported = simulated_profiles()["rx7800xt-vulkan-16gb"].model_dump_json()
    path = tmp_path / "their-machine.json"
    path.write_text(exported)
    loaded = load_simulated(str(path))
    assert loaded.detected_tier == "16gb" and loaded.source == "their-machine.json"


@pytest.mark.skipif(
    not os.environ.get("FRAMESTUDIO_EXPECT_TIER"),
    reason="detection smoke: set FRAMESTUDIO_EXPECT_TIER to this machine's tier",
)
def test_detection_smoke_on_this_machine(tmp_path: Path) -> None:
    """On each test machine: FRAMESTUDIO_EXPECT_TIER=6gb uv run pytest -k smoke
    (and FRAMESTUDIO_EXPECT_GPU="RTX 3060" to check the name)."""
    profile = hw.detect(tmp_path)
    assert profile.detected_tier == os.environ["FRAMESTUDIO_EXPECT_TIER"], profile
    if expected := os.environ.get("FRAMESTUDIO_EXPECT_GPU"):
        assert profile.gpu and expected in profile.gpu.name, profile
    assert profile.ram_gb > 1 and profile.disk_free_gb > 0
    if profile.gpu and profile.gpu.vendor == "nvidia":
        assert profile.driver_ok is not False, profile.notes
