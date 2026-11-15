"""From a hardware profile to what setup preselects (plan step M3.2).

Each model in a pack gets a variant: the one curated for the tier when it
fits or offloads there, otherwise the best that does (the largest that fits,
then the smallest that offloads), otherwise the most likely to work. A pack
is preselected on its tiers when what it holds fits or offloads. When no
generation pack is preselected the recommendation is API-first: hosted
models do the work and nothing large is downloaded, never an empty preset.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from framestudio.hardware import HardwareProfile, Tier
from framestudio.local_models import Cover, Kind, License, LocalCatalog, Pack
from framestudio.local_models.fit import RANK, Fit, Rating, rate, rated_profile
from framestudio.local_models.timings import TimeEstimate, Timings, VerifiedOn

_ALWAYS = ConfigDict(json_schema_serialization_defaults_required=True)
#: Free disk to keep beyond the downloads (temporary files, the library).
DISK_HEADROOM_GB = 10.0
#: Packs that make pictures or clips (the rest are tools and the Director).
GENERATION: tuple[Cover, ...] = ("stills", "edits", "video")


class VariantFit(BaseModel):
    model_config = _ALWAYS

    variant_id: str
    label: str
    fit: Fit
    bytes: int
    #: Curated for this machine's tier.
    curated: bool
    #: Hardware reports in which it ran (M3.7), this tier's first.
    verified_on: list[VerifiedOn]
    #: The model's default generation with it here, once loaded (M3.7);
    #: None until something of the model was measured.
    estimate: TimeEstimate | None


class ModelChoice(BaseModel):
    model_config = _ALWAYS

    model_id: str
    name: str
    kind: Kind
    use: str
    license_id: str
    license: License
    #: The variant setup would download here.
    variant: VariantFit
    #: Every variant, rated, best first.
    variants: list[VariantFit]


class PackChoice(BaseModel):
    model_config = _ALWAYS

    id: str
    name: str
    description: str
    covers: list[Cover]
    #: The best of what it holds (models that cannot run here are left out).
    rating: Rating
    preselected: bool
    #: Download size of the models it would install here (shared files once).
    bytes: int
    #: What it would install here (for "best" packs, the one that suits best).
    models: list[ModelChoice]
    #: The other candidates and the extras, rated, not installed by default.
    alternatives: list[ModelChoice]


class ProviderAdvice(BaseModel):
    model_config = _ALWAYS

    #: A connection id, or "llm" for any of the language-model providers.
    id: str
    reason: str
    recommended: bool


class Recommendation(BaseModel):
    model_config = _ALWAYS

    tier: Tier
    mode: Literal["local", "hybrid", "api_first"]
    packs: list[PackChoice]
    #: Download size of the preselected packs (shared files once).
    selected_bytes: int
    disk_free_gb: float
    disk_ok: bool
    #: What runs here and what is better done by hosted models.
    covers: dict[str, Literal["local", "api"]]
    providers: list[ProviderAdvice]
    notes: list[str]


def _variant_fit(
    catalog: LocalCatalog,
    model_id: str,
    variant_id: str,
    fit: Fit,
    profile: HardwareProfile,
    timings: Timings | None,
) -> VariantFit:
    variant = catalog.models[model_id].variants[variant_id]
    verified, estimate = (
        timings.for_variant(model_id, variant_id, profile) if timings else ([], None)
    )
    return VariantFit(
        variant_id=variant_id,
        label=variant.label,
        fit=fit,
        bytes=catalog.variant_bytes(variant, fit.engine),
        curated=profile.tier in variant.curated_on,
        verified_on=verified,
        estimate=estimate if fit.rating != "wont_fit" else None,
    )


def choose(
    catalog: LocalCatalog,
    model_id: str,
    profile: HardwareProfile,
    tier: Tier,
    timings: Timings | None = None,
) -> ModelChoice:
    """The variant of ``model_id`` setup would pick here, with every variant rated."""
    model = catalog.models[model_id]
    fits = {vid: rate(v, profile) for vid, v in model.variants.items()}
    size = {vid: v.vram_gb for vid, v in model.variants.items()}
    usable = [vid for vid, f in fits.items() if f.rating in ("fits", "offload")]
    curated = [vid for vid in usable if tier in model.variants[vid].curated_on]
    if curated:
        chosen = curated[0]
    elif any(fits[v].rating == "fits" for v in usable):
        chosen = max((v for v in usable if fits[v].rating == "fits"), key=lambda v: size[v])
    elif usable:
        chosen = min(usable, key=lambda v: size[v])
    else:  # nothing runs well: the one most likely to work
        chosen = min(fits, key=lambda v: (RANK[fits[v].rating], size[v]))
    ordered = sorted(fits, key=lambda v: (RANK[fits[v].rating], -size[v]))
    timed = profile.model_copy(update={"tier": tier})
    return ModelChoice(
        model_id=model_id,
        name=model.name,
        kind=model.kind,
        use=model.use,
        license_id=model.license,
        license=catalog.licenses[model.license],
        variant=_variant_fit(catalog, model_id, chosen, fits[chosen], timed, timings),
        variants=[_variant_fit(catalog, model_id, v, fits[v], timed, timings) for v in ordered],
    )


def _bytes(catalog: LocalCatalog, choices: list[ModelChoice]) -> int:
    files = {
        f
        for c in choices
        for f in catalog.models[c.model_id]
        .variants[c.variant.variant_id]
        .files_for(c.variant.fit.engine)
    }
    return sum(catalog.files[f].bytes for f in files)


def _usable(choice: ModelChoice) -> bool:
    return choice.variant.fit.rating in ("fits", "offload")


def _pick(pack: Pack, choices: list[ModelChoice]) -> list[ModelChoice]:
    """What a pack installs: every model that runs well ("all"), or for "best"
    the first curated for this tier, else the first that runs well; when
    nothing does, what might (experimental), so it can still be tried."""
    usable = [c for c in choices if _usable(c)]
    if pack.pick == "all":
        return usable or [c for c in choices if c.variant.fit.rating == "experimental"]
    curated = [c for c in usable if c.variant.curated]
    if curated or usable:
        return [(curated or usable)[0]]
    trying = [c for c in choices if c.variant.fit.rating == "experimental"]
    return trying[:1]


def _pack(
    catalog: LocalCatalog,
    pack_id: str,
    pack: Pack,
    profile: HardwareProfile,
    tier: Tier,
    timings: Timings | None,
) -> PackChoice:
    choices = [choose(catalog, m, profile, tier, timings) for m in pack.models]
    installs = _pick(pack, choices)
    if installs and all(_usable(c) for c in installs):
        rating: Rating = (
            "fits" if all(c.variant.fit.rating == "fits" for c in installs) else "offload"
        )
    else:
        rating = "experimental" if installs else "wont_fit"
    taken = {c.model_id for c in installs}
    extras = [choose(catalog, m, profile, tier, timings) for m in pack.extras]
    alternatives = [c for c in [*choices, *extras] if c.model_id not in taken]
    return PackChoice(
        id=pack_id,
        name=pack.name,
        description=pack.description,
        covers=list(pack.covers),
        rating=rating,
        preselected=tier in pack.preselect_on and rating in ("fits", "offload"),
        bytes=_bytes(catalog, installs),
        models=installs,
        alternatives=sorted(alternatives, key=lambda c: RANK[c.variant.fit.rating]),
    )


def recommend(
    catalog: LocalCatalog, profile: HardwareProfile, timings: Timings | None = None
) -> Recommendation:
    """What setup preselects for this machine (its tier as set); with
    ``timings``, each variant's verified-on reports and time estimate."""
    tier = profile.tier
    rated = rated_profile(profile, catalog)
    packs = [
        _pack(catalog, pack_id, pack, rated, tier, timings)
        for pack_id, pack in catalog.packs.items()
    ]
    chosen = [p for p in packs if p.preselected]
    selected = [c for p in chosen for c in p.models]
    selected_bytes = _bytes(catalog, selected)
    covered = {cover for p in chosen for cover in p.covers}
    covers: dict[str, Literal["local", "api"]] = {
        cover: "local" if cover in covered else "api"
        for cover in ("stills", "edits", "video", "tools", "director")
    }
    generation = [p for p in chosen if set(p.covers) & set(GENERATION)]
    if not generation:
        mode: Literal["local", "hybrid", "api_first"] = "api_first"
    elif covers["stills"] == "local" and covers["video"] == "local":
        mode = "local"
    else:
        mode = "hybrid"

    notes = list(profile.notes)
    if mode == "api_first":
        notes.append(
            "No local image or video model is a good fit for this machine; hosted models do "
            "that work, and the packs below stay available to try."
        )
    if rated.accelerator == "rocm":
        notes.append("Local models are not verified on ROCm yet; they are offered as experimental.")
    disk_free = profile.disk_free_gb
    disk_ok = selected_bytes / 1e9 + DISK_HEADROOM_GB <= disk_free
    if not disk_ok:
        notes.append(
            f"The preselected packs need {selected_bytes / 1e9:.1f} GB and {disk_free:g} GB is "
            "free; choose fewer, or free some space first."
        )
    providers = [
        ProviderAdvice(
            id="llm",
            reason="For the Director, prompt help and captions.",
            recommended=True,
        ),
        ProviderAdvice(
            id="google",
            reason="For stills and edits"
            + (" beyond what runs here." if covers["edits"] == "local" else "."),
            recommended=covers["edits"] == "api",
        ),
        ProviderAdvice(
            id="byteplus",
            reason="For finished video"
            + (" (drafts run here)." if covers["video"] == "local" else "."),
            recommended=covers["video"] == "api",
        ),
        ProviderAdvice(
            id="fal", reason="For many more hosted models on one key.", recommended=False
        ),
    ]
    return Recommendation(
        tier=tier,
        mode=mode,
        packs=packs,
        selected_bytes=selected_bytes,
        disk_free_gb=disk_free,
        disk_ok=disk_ok,
        covers=covers,
        providers=providers,
        notes=list(dict.fromkeys(notes)),
    )


def all_models(
    catalog: LocalCatalog, profile: HardwareProfile, timings: Timings | None = None
) -> list[ModelChoice]:
    """Every local model with its variants rated for this machine."""
    rated = rated_profile(profile, catalog)
    return [choose(catalog, m, rated, profile.tier, timings) for m in catalog.models]
