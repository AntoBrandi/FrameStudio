"""M3.2: variants, fit rating and recommendations. Every tier gets a sensible
preset, tiers where nothing fits get an API-first preset instead of an empty
one, and no curated variant exceeds its tier's VRAM or RAM."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.hardware import TIERS, HardwareProfile, finish, simulated_profiles, with_tier
from framestudio.local_models import local_catalog
from framestudio.local_models.fit import rate
from framestudio.local_models.recommend import choose, recommend

from .conftest import AUTH, BASE_URL

CATALOG = local_catalog()


def floor_profile(tier: str) -> HardwareProfile:
    """The weakest machine of ``tier`` (catalog.yaml's tier_floors)."""
    floor = CATALOG.tier_floors[tier]  # type: ignore[index]
    unified = floor.accelerator == "mps"
    return finish(
        HardwareProfile(
            accelerator=floor.accelerator,
            vram_gb=floor.unified_gb if unified else floor.vram_gb,
            unified_memory=unified,
            ram_gb=floor.unified_gb if unified else floor.ram_gb,
            disk_free_gb=500,
            os="macos" if unified else "linux",
            detected_tier="cpu",
            tier="cpu",
            tags=["cpu"],
        )
    )


def test_the_catalog_is_whole() -> None:
    assert len(CATALOG.models) >= 10 and set(CATALOG.packs) == {
        "image-starter", "edit-tools", "image-quality", "video-drafts", "offline-director",
    }  # fmt: skip
    used = {f for m in CATALOG.models.values() for v in m.variants.values() for f in v.files}
    assert used == set(CATALOG.files)  # no file is listed and never used
    assert {m.license for m in CATALOG.models.values()} <= set(CATALOG.licenses)
    for model in CATALOG.models.values():
        for variant in model.variants.values():
            assert CATALOG.variant_bytes(variant) > 0
    # Licenses that limit commercial use must be accepted before downloading.
    for license_ in CATALOG.licenses.values():
        assert license_.accept == (license_.commercial != "yes")


@pytest.mark.parametrize("tier", TIERS)
def test_floor_profiles_land_in_their_tier(tier: str) -> None:
    assert floor_profile(tier).detected_tier == tier


@pytest.mark.parametrize(
    ("model_id", "variant_id", "tier"),
    sorted(
        (m, v, t)
        for m, model in CATALOG.models.items()
        for v, variant in model.variants.items()
        for t in variant.curated_on
    ),
)
def test_no_curated_variant_exceeds_its_tier(model_id: str, variant_id: str, tier: str) -> None:
    """The plan's rule test: a variant curated for a tier fits, or offloads,
    on that tier's weakest machine."""
    variant = CATALOG.models[model_id].variants[variant_id]
    fit = rate(variant, floor_profile(tier))
    assert fit.rating in ("fits", "offload"), fit.reason


# What each simulated machine is offered: mode, then each preselected
# generation pack with the model and variant it installs (edit tools aside).
EXPECTED = {
    "cpu-only": ("api_first", {}),
    "gtx1650-4gb": ("api_first", {}),
    "intel-mac-16gb": ("api_first", {}),
    "old-driver-rtx2070-8gb": ("api_first", {}),
    "rx7900xtx-rocm-24gb": ("api_first", {}),
    "m1-8gb": ("api_first", {}),
    # INT8 since the M3.6 benchmark on this laptop (13 s a still, GGUF Q4_K_M 28 s).
    "laptop-rtx3060-6gb": ("hybrid", {"image-starter": "z-image-turbo/int8"}),
    "desktop-rtx4060-8gb": ("hybrid", {"image-starter": "z-image-turbo/gguf-q6_k"}),
    "rtx3080-10gb": ("hybrid", {"image-starter": "z-image-turbo/gguf-q6_k"}),
    "rtx3060-12gb": (
        "local",
        {
            "image-starter": "z-image-turbo/gguf-q8_0",
            "image-quality": "qwen-image-edit-2511/gguf-q3_k_m",
            "video-drafts": "wan2.2-ti2v-5b/gguf-q8_0",
        },
    ),
    # 24 GB of RAM is too little to offload Qwen-Image-Edit: FLUX.2 klein instead.
    "wsl-rtx4070-12gb": (
        "local",
        {
            "image-starter": "z-image-turbo/gguf-q8_0",
            "image-quality": "flux2-klein-4b/gguf-q8_0",
            "video-drafts": "wan2.2-ti2v-5b/gguf-q8_0",
        },
    ),
    "rtx4080-16gb": (
        "local",
        {
            "image-starter": "z-image-turbo/bf16",
            "image-quality": "qwen-image-edit-2511/gguf-q4_k_m",
            "video-drafts": "wan2.2-ti2v-5b/gguf-q8_0",
        },
    ),
    "rtx4090-24gb": (
        "local",
        {
            "image-starter": "z-image-turbo/bf16",
            "image-quality": "qwen-image-edit-2511/gguf-q4_k_m",
            "video-drafts": "ltx-2.5/gguf-q4_k_m",
        },
    ),
    "rtx5090-32gb": (
        "local",
        {
            "image-starter": "z-image-turbo/bf16",
            "image-quality": "qwen-image-edit-2511/gguf-q8_0",
            "video-drafts": "ltx-2.5/gguf-q8_0",
        },
    ),
    # Vulkan: stable-diffusion.cpp runs the GGUF stills; no video yet.
    "rx7800xt-vulkan-16gb": (
        "hybrid",
        {"image-starter": "z-image-turbo/gguf-q8_0", "image-quality": "flux2-klein-4b/gguf-q8_0"},
    ),
    "arc-a770-vulkan-16gb": (
        "hybrid",
        {"image-starter": "z-image-turbo/gguf-q8_0", "image-quality": "flux2-klein-4b/gguf-q8_0"},
    ),
    "m3-pro-18gb": ("hybrid", {"image-starter": "z-image-turbo/gguf-q4_k_m"}),
    "m4-pro-24gb": ("hybrid", {"image-starter": "z-image-turbo/gguf-q8_0"}),
    "m3-max-36gb": (
        "hybrid",
        {
            "image-starter": "z-image-turbo/gguf-q8_0",
            "image-quality": "qwen-image-edit-2511/gguf-q4_k_m",
        },
    ),
    "m4-max-48gb": (
        "hybrid",
        {"image-starter": "z-image-turbo/bf16", "image-quality": "qwen-image-edit-2511/gguf-q8_0"},
    ),
    "m2-ultra-128gb": (
        "local",
        {
            "image-starter": "z-image-turbo/bf16",
            "image-quality": "qwen-image-edit-2511/gguf-q8_0",
            "video-drafts": "wan2.2-ti2v-5b/fp16",
        },
    ),
}


def test_every_simulated_machine_has_an_expectation() -> None:
    assert set(EXPECTED) == set(simulated_profiles())


@pytest.mark.parametrize(("name", "expected"), sorted(EXPECTED.items()))
def test_profile_to_preselected_packs(name: str, expected: tuple[str, dict[str, str]]) -> None:
    mode, packs = expected
    advice = recommend(CATALOG, simulated_profiles()[name])
    assert advice.mode == mode
    chosen = {
        p.id: "/".join((p.models[0].model_id, p.models[0].variant.variant_id))
        for p in advice.packs
        if p.preselected and p.id != "edit-tools"
    }
    assert chosen == packs
    # Never an empty preset: tools that run anywhere, or hosted providers to connect.
    assert any(p.preselected for p in advice.packs) or advice.mode == "api_first"
    assert next(p for p in advice.packs if p.id == "edit-tools").preselected
    if mode == "api_first":
        assert advice.covers["stills"] == "api" and advice.notes
        assert {p.id for p in advice.providers if p.recommended} >= {"llm", "google", "byteplus"}
    assert not next(p for p in advice.packs if p.id == "offline-director").preselected


@pytest.mark.parametrize("tier", TIERS)
def test_every_tier_gets_a_sensible_preset(tier: str) -> None:
    advice = recommend(CATALOG, floor_profile(tier))
    starter = next(p for p in advice.packs if p.id == "image-starter")
    if advice.mode == "api_first":
        assert not starter.preselected
    else:
        assert starter.preselected and starter.models[0].variant.curated
    assert advice.selected_bytes > 0  # at least the tools
    assert advice.disk_ok


def test_the_6gb_laptop_in_detail() -> None:
    laptop = simulated_profiles()["laptop-rtx3060-6gb"]
    advice = recommend(CATALOG, laptop)
    starter, tools, quality, video = (
        next(p for p in advice.packs if p.id == pack_id)
        for pack_id in ("image-starter", "edit-tools", "image-quality", "video-drafts")
    )
    assert starter.bytes == CATALOG.variant_bytes(CATALOG.models["z-image-turbo"].variants["int8"])
    assert tools.rating == "fits" and len(tools.models) == 4
    # Offered, not preselected: FLUX.2 klein fits; FLUX.2 dev and SDXL are extras.
    assert not quality.preselected and quality.models[0].model_id == "flux2-klein-4b"
    assert {a.model_id for a in quality.alternatives} == {
        "qwen-image-edit-2511",
        "flux2-dev",
        "sdxl-base",
    }
    # Video drafts run, offloading (M3.6 measured 2 minutes for a 2 s 480p draft):
    # offered, not preselected on this tier.
    assert video.rating == "offload" and video.models[0].model_id == "wan2.2-ti2v-5b"
    assert video.models[0].variant.variant_id == "fp8" and not video.preselected
    assert advice.covers == {
        "stills": "local", "edits": "api", "video": "api", "tools": "local", "director": "api",
    }  # fmt: skip
    assert advice.selected_bytes == starter.bytes + tools.bytes


def test_fit_reasons() -> None:
    laptop = simulated_profiles()["laptop-rtx3060-6gb"]
    z = CATALOG.models["z-image-turbo"].variants
    wan = CATALOG.models["wan2.2-ti2v-5b"].variants["gguf-q4_k_m"]
    assert rate(z["gguf-q4_k_m"], laptop).rating == "fits"
    assert rate(z["gguf-q8_0"], laptop).rating == "offload"
    assert rate(z["bf16"], laptop).rating == "offload"  # ran there (M3.6 benchmark)
    assert rate(wan, laptop).rating == "offload"  # measured there (M3.6)
    small_ram = laptop.model_copy(update={"ram_gb": 12.0})
    assert rate(wan, small_ram).reason == "Needs 16 GB of RAM to offload; this machine has 12 GB."
    eight = laptop.model_copy(update={"vram_gb": 8.0, "ram_gb": 12.0})
    assert rate(wan, eight).reason == "Needs 16 GB of RAM to offload; this machine has 12 GB."
    qie = CATALOG.models["qwen-image-edit-2511"].variants["gguf-q3_k_m"]
    twelve = laptop.model_copy(update={"vram_gb": 12.0, "ram_gb": 24.0})
    assert "Needs 32 GB of RAM to offload" in rate(qie, twelve).reason
    ltx = CATALOG.models["ltx-2.5"].variants["gguf-q3_k_m"]
    assert "at least 12 GB of GPU memory" in rate(ltx, laptop).reason

    old = simulated_profiles()["old-driver-rtx2070-8gb"]
    assert "driver is too old" in rate(z["gguf-q4_k_m"], old).reason
    birefnet = CATALOG.models["birefnet"].variants["default"]
    assert rate(birefnet, old).model_dump() == {
        "rating": "fits", "engine": "comfyui", "on_cpu": True, "reason": "Runs on the CPU.",
    }  # fmt: skip

    rocm = simulated_profiles()["rx7900xtx-rocm-24gb"]
    assert rate(z["bf16"], rocm).reason == "Not verified on ROCm yet."
    vulkan = simulated_profiles()["rx7800xt-vulkan-16gb"]
    assert rate(z["bf16"], vulkan).reason == "No engine runs it on Vulkan yet."
    assert rate(z["gguf-q8_0"], vulkan).model_dump()["engine"] == "sdcpp"

    m1 = simulated_profiles()["m1-8gb"]
    assert "this Mac has 8 GB" in rate(z["gguf-q4_k_m"], m1).reason
    cpu = simulated_profiles()["cpu-only"]
    assert rate(z["gguf-q4_k_m"], cpu).rating == "experimental"  # slow stills through sd.cpp
    assert rate(z["bf16"], cpu).reason == "Needs a GPU."


def test_shared_files_are_counted_once() -> None:
    laptop = simulated_profiles()["laptop-rtx3060-6gb"]
    z = choose(CATALOG, "z-image-turbo", laptop, "6gb")
    klein = choose(CATALOG, "flux2-klein-4b", laptop, "6gb")
    shared = set(CATALOG.models["z-image-turbo"].variants[z.variant.variant_id].files) & set(
        CATALOG.models["flux2-klein-4b"].variants[klein.variant.variant_id].files
    )
    assert shared == {"qwen3-4b-fp8"}  # the same Qwen3 4B text encoder
    starter_and_quality = with_tier(laptop, "12gb")
    advice = recommend(CATALOG, starter_and_quality)
    total = sum(p.bytes for p in advice.packs if p.preselected)
    assert advice.selected_bytes <= total


def test_a_tier_set_by_hand_rates_that_tiers_machine() -> None:
    laptop = simulated_profiles()["laptop-rtx3060-6gb"]
    advice = recommend(CATALOG, with_tier(laptop, "12gb"))
    assert advice.tier == "12gb" and advice.mode == "local"
    video = next(p for p in advice.packs if p.id == "video-drafts")
    assert video.preselected and video.models[0].variant.variant_id == "gguf-q8_0"
    assert recommend(CATALOG, with_tier(laptop, "cpu")).mode == "api_first"


def test_the_setup_api(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FRAMESTUDIO_FAKE_HW", "old-driver-rtx2070-8gb")
    app = create_app(Config(data_dir=config.data_dir, token=config.token))
    with TestClient(app, base_url=BASE_URL, headers=AUTH) as client:
        report = client.get("/api/setup/preflight").json()
        checks = {c["id"]: c for c in report["checks"]}
        assert report["ok"] is False and checks["driver"]["status"] == "fail"
        assert "525.60.13" in checks["driver"]["fix"]
        assert checks["ram"]["status"] == "pass" and checks["data"]["status"] == "pass"
        assert checks["disk"]["detail"].startswith("90 GB free")

        advice = client.get("/api/setup/recommendations").json()
        assert advice["mode"] == "api_first" and advice["tier"] == "8gb"
        preview = client.get("/api/setup/recommendations", params={"tier": "24gb"}).json()
        assert preview["tier"] == "24gb"
        assert client.get("/api/setup/recommendations", params={"tier": "huge"}).status_code == 422

        models = client.get("/api/local-models").json()
        assert len(models) == len(CATALOG.models)
        z = next(m for m in models if m["model_id"] == "z-image-turbo")
        assert len(z["variants"]) == len(CATALOG.models["z-image-turbo"].variants)
        assert z["license"]["commercial"] == "yes"
        flux_dev = next(m for m in models if m["model_id"] == "flux2-dev")
        assert flux_dev["license"]["accept"] is True and flux_dev["license"]["commercial"] == "no"


def test_every_pinned_file_has_a_real_checksum() -> None:
    """A gated repository hides the SHA-256 (M3.6 caught a masked one)."""
    for file_id, entry in CATALOG.files.items():
        assert re.fullmatch(r"[0-9a-f]{64}", entry.sha256), file_id
        assert re.fullmatch(r"[0-9a-f]{40}", entry.revision), file_id
