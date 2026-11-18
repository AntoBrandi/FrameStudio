# FrameStudio: notes for coding agents

Work follows the build plan: https://claude.ai/artifact/1KprF7PcfuMVMvEaSicamN. Steps have IDs
(M0.1 … M10.x), each with Build / Done when / Tests / Depends on. A step is finished when its
"Done when" line can be shown live and its listed tests exist and pass. v1 path:
M0 → M1 → M2 → M4 → M5 → M6; M3 (setup and local models) runs in parallel and never blocks it.

## Hard rules

- **No app logic in Electron** (`desktop/`). The backend serves the UI; the shell only opens a
  window, signs it in and adds OS extras. Anything a browser user needs belongs in `ui/` + `backend/`.
- **Local-first network policy.** No outbound call unless the user enabled that provider or started
  that download. No CDN assets (fonts are bundled; Swagger UI is disabled for this reason).
- **Every `/api` route is behind the access guard** (`backend/framestudio/security.py`). Only
  `GET /api/health` and `POST /api/auth/session` are public. Do not add exceptions casually.
- **Hardware support is data, not code paths** (plan D2). Never size defaults to one machine.
- **Schema change = Alembic migration + test.** `tests/test_migrations.py` fails on model drift.
- **API change = `bun run api:gen`** and commit `ui/src/api/openapi.json` + `schema.d.ts`.
- **Paid remote work is never submitted twice**: store the provider task ID before polling; see
  `backend/framestudio/jobs/queue.py`.
- **Keys stay in the backend.** API keys live in `framestudio.vault` (OS keyring, or the encrypted
  `secrets.enc`); never in the database, a log line, an API response or a URL. Outbound HTTP only
  through `services.outbound.client(provider)` (`framestudio/net.py`), which enforces each
  provider's host allowlist and on/off switch; `tests/test_net.py` fails if anything else dials out.
  Hosted spending goes through `services.usage` (check or reserve against the monthly cap first).
- Tests and E2E backends run with `FRAMESTUDIO_SECRETS=file` (never the real keyring);
  E2E also sets `FRAMESTUDIO_FAKE_PROVIDERS=1` (key checks answered locally; `fs-test-ok…` passes).
- UI strings go through i18n (`ui/src/i18n/en.json`).

## Commands

`bun run dev` · `bun run dev:web` · `bun run start` · `bun run lint` · `bun run typecheck` ·
`bun run test` · `bun run test:e2e` · `bun run api:gen`. Backend only: `cd backend && uv run pytest`.
Playwright's `--project` flag is variadic: put file arguments before it. `e2e/electron-library.spec.ts`
is serial (tests build on each other): run the whole file, not one test with `-g`.
Test media: `backend/tests/fixtures/media` (regenerate with `make_corpus.py`).

## Layout

- `backend/framestudio/`: `app.py` (factory), `security.py`, `settings.py`, `events.py`,
  `jobs/` (queue, fake jobs), `catalog/` (ModelSpec, one YAML per model in `catalog/models/`,
  param validation, JSON Schema, cost estimates), `generation.py` (generations → jobs → assets;
  `GenerateJob` on the GPU lane for local providers, `GenerateRemoteJob` on the network lane for
  hosted ones), `providers/` (protocols, error taxonomy, retries; mock and mock-cloud), `llm/`
  (vendor-neutral LLM interface, scripted `FakeLLM`, `MeteredLLM` for caps and usage; adapters
  `anthropic_api.py`, `openai_api.py`, `gemini_api.py`; `registry.py` builds them from the
  connections that are on and resolves the model per task; `pricing.py`),
  `connections/` (provider registry with hosts and key checks, connection service), `vault.py`
  (keys), `net.py` (outbound policy), `usage.py` (ledger, monthly caps), `media/` (content-addressed store, ffmpeg),
  `library/` (ingest and media detection, asset queries, projects and folders, FTS5 search),
  `db/` (models, migrations), `api/`.
- `backend/tests/contracts/`: suites every generation and LLM provider must pass. A new catalog
  model needs a provider harness there; its catalog fixtures are generated and checked.
- Provider failures are `ProviderError` (kind + code). Never retry a hosted `submit` (it may be
  paid); status and download go through `with_retries`.
- LLM adapters keep each provider's raw reply in `Message.native` and replay it unchanged
  (Claude thinking blocks, OpenAI encrypted reasoning, Gemini thought signatures): never rebuild
  an assistant turn from `parts` when `native` holds that provider's copy. Adapters must be given
  a transport (`services.outbound.transport(provider)`).
- LLM features: `llm/prompt_help.py` (Enhance), `library/describe.py` (Describe job, name
  suggestions). They get their model from `services.llm_registry.for_task(...)`; the offline demo
  answers them through `llm/fake.py: demo`. Describing sends pictures to a provider: keep it opt-in.
- Hosted generation (M2.7, M2.8): connections also bring generation providers
  (`llm/registry.py` `GENERATORS`): Google → `providers/gemini_image.py` (one call, job kind
  `generate.hosted`), BytePlus → `providers/seedance.py` (polled task, `generate.remote`). Their
  test stand-ins are `tests/contracts/gemini_image_wire.py` and `byteplus_wire.py` (prompts with
  "blocked"/"slow"/"inactive" steer them). Host allowlists accept `*.domain` wildcards.
- fal.ai (M2.10): `providers/fal.py` (queue), `catalog/fal_import.py` (entries built from fal's
  OpenAPI schemas and prices, written to `<data>/catalog/`, loaded with the built-in catalog;
  `provider_inputs` maps FrameStudio inputs to the endpoint's fields). Offline demo models live in
  `connections/fake.py` (`FAL_DEMO`); the test queue is `tests/contracts/fal_wire.py`.
- Auto (M2.9): `router.py` picks by each catalog entry's `auto_rank` among models that fit and can
  run; viewer hand-offs fill the composer through `features/generate/handoffs.ts` and its store.
- Elements (M4.1): `library/elements.py` (handles unique per scope: `scope_key` is the project id
  or "global", so a project may reuse a global handle; media are library assets in order, the first
  is primary, trashed ones drop out; editing the description or media bumps `version`; export as
  CSV, media named by sha256, or a zip with `elements.json` and the files; CSV import finds media by
  content, zip import ingests them), `api/elements_api.py`. UI: `features/elements/` (`ElementsPage`,
  `ElementEditor`; its `slugify` mirrors the backend's).
- Prompt tokens (M4.3): a prompt is a token list (`text`, `element` @handle, `move` #name,
  `skill` /name); `prompt` text is its rendering. `framestudio/prompts.py` is the only parser
  (`POST /api/prompts/parse`, also used when a generation arrives as text); `@` is always a token
  (unknown handles warn), `#`/`/` only for known moves and skills. Generations store
  `prompt_tokens` and record `element_uses` ("Used in"). UI: `features/generate/tokens.ts`, the
  `TokenNode` chips and `@` menu in `PromptEditor.tsx`; the composer store keeps drafts as tokens.
  Enter priorities there: @ menu (CRITICAL) > pick guard (HIGH) > send (NORMAL).
- Reference resolver (M4.4): `framestudio/references.py` turns tokens + attached pictures into
  what a model gets, by strategy from its catalog limits: `multi_reference` (attached first, then
  each element's primary, then more angles, ≤3 each, numbered "image N" in the prompt),
  `single_image` (`max_references: 1`; fal image-to-image endpoints map one `image_url` to the
  `reference` input), `description` (no pictures, or start/end frames). Element descriptions follow
  the prompt; over-limit pictures and descriptions are dropped with warnings. Stored per generation
  in `generations.resolved` (the job sends that prompt and those pictures; `reference_ids` stays the
  hand-attached ones). `POST /api/generations/preview` returns it; the composer's Preview shows it.
  Golden requests: `tests/golden/references/` (rewrite with `FRAMESTUDIO_UPDATE_GOLDEN=1`).
- Reference picker (M4.5): `features/generate/ReferencePicker.tsx` is the one picture picker
  (composer references, start/end frames, an element's pictures): tabs Recent, Uploads,
  Generations, Liked (asset `provenance`/`liked` filters), plus Elements and Presets when given
  `elements`. The composer hosts it; picked elements become chips in the prompt. Its counter is
  attached + one per element with pictures against the model's limit (elements are unlimited when
  the model takes no pictures). E2E tests sharing a backend use unique names per run.
- Element generators (M4.6): `library/element_generators.py` (recipes character_sheet,
  location_set, prop_turnaround, turntable; one generation per view, prompt = text + element token +
  text; Nano Banana / Seedance first, else the router). Views are pinned to the element's pictures
  at start (`references` + `element_pictures=False`), so early results do not feed later views.
  Generations with `attach_element_id` add their result to the element in `_store_output`
  (atomic version bump first). `/api/elements/recipes`, `/api/elements/{id}/generate[/estimate]`;
  UI `features/elements/GenerateViews.tsx`. Stand-in gotcha: a prompt containing "slow" stays
  queued forever in `FakeBytePlus` (likewise "blocked"/"inactive" fail).
- Cinema controls (M5): `framestudio/cinema/` — `vocab.yaml` (every picker choice with its
  sentence `phrase` and diffusion `tags`; move ids are `#move` prompt tokens), `ShotSpec` in
  `__init__.py` (film, camera, ordered moves, palette, lighting; stored as `generations.shot`),
  `compiler.py` (profiles per model family: gemini, seedance, diffusion, generic, chosen by the
  catalog's `prompt_profile` or provider; section order, drop order at the length limit, negatives
  inline/param/drop, native params). The resolver (M4.4) calls the compiler, so Preview shows the
  prompt by section. `adherence.py` measures which controls each model follows (fixed-seed A/B,
  picture metrics or a vision-model judge asked twice with the pictures swapped); built-in results
  in `adherence.yaml`, runs saved to `<data>/adherence.json`; ignored controls are flagged.
  Compiler goldens: `tests/golden/compiler/` (`FRAMESTUDIO_UPDATE_GOLDEN=1`).
- Shot pickers (M5.2): UI `features/cinema/` — `ShotChips` (chips above the prompt) opens
  `FilmPicker` (genre, era, pace carousels: radio groups) and `CameraPicker` (body, lens, focal,
  aperture drums: listboxes); they write the composer store's `shots[mode]` (persisted).
  Preview artwork: `cinema/previews.yaml` + `framestudio previews` (talks to a running backend
  through `net.backend_client`; `--dry-run` prices it, a run needs `--budget`); installed files in
  `framestudio/cinema/previews/`, listed in `/api/cinema/vocab` and served from
  `/api/cinema/previews/...`; until then `PreviewArt` draws placeholders.
- Camera moves (M5.3): #move tokens in the prompt are the shot's moves, in prompt order (`shot.moves`
  is for the API and the Director). Vocab entries can carry per-profile wording (`profiles:
{seedance: …}`: BytePlus's camera verbs); the seedance profile notes more than two moves.
  UI: `#` typeahead (`MovesPlugin` in `PromptEditor.tsx`, video only), `MovesPicker` and the Moves
  chip; token edits in `features/cinema/moves.ts`. `cinema/motion.py` measures a clip's zoom
  divergence (dolly in > 0, static ≈ 0) for smoke checks. Do not run `npx prettier --write src`
  from `ui/`: it reformats the generated `openapi.json` (the ignore file lives at the root).
- Palettes (M5.4): `cinema/colour.py` (sRGB↔CIELAB), `cinema/palette.py` (seeded k-means extraction
  dark to light with picture shares, words from named colours, `.cube` LUT pulling colours toward
  the palette, `grade()` via ffmpeg `lut3d`), `cinema/presets.py` (saved presets in the `presets`
  table, kinds palette and lighting; `GradeJob` on the new `cpu` lane writes a graded copy).
  Routes under `/api/cinema/` (`palettes/extract`, `presets`, `grade/{asset_id}`). UI:
  `PalettePicker`, `GradeDialog` (viewer's Colour grade). i18n: `palette.*` is the command
  palette; colour palettes use `colourPalette.*` (never overwrite an existing i18n section).
- Lighting (M5.5): `Rig` / `Light` in `cinema/__init__.py` (1–4 lights; azimuth 0 = from the camera
  side, 90 = screen right, 180 = behind; elevation −90…90; colour, intensity, softness; ambient).
  Every lighting preset in `vocab.yaml` has a `rig`; `cinema/lighting.py` `describe()` turns a rig
  into words (key/fill/rim roles, direction, contrast), and the compiler uses them when
  `shot.lighting.rig` is set (the preset stays as where the edit began; `label` names a saved rig).
  Saved rigs are `presets` of kind lighting; `POST /api/cinema/lighting/describe`. UI:
  `LightingPicker` (presets, saved rigs, sliders, quick directions, live words) with
  `LightSphere.tsx` (three.js, lazy-loaded; drag markers on the guide sphere), falling back to an
  SVG diagram without WebGL (jsdom). The picker is a modal: the chips behind it are hidden from the
  accessibility tree while it is open.
- Studio (M5.6): `features/studio/` — `StudioHome` (`/studio`: hero `Composer` with a "Save to"
  target; `prepare` creates a project named by `projectNameFrom` before the generation is sent,
  then the page opens it; `MyProjects` grid), `Workspace.tsx` (`/studio/$projectId`, search
  `tab` = assets | brief | settings | elements | trash | storyboard | canvas, `director` for the
  right panel; assets get `InProgress` (the project's running or recently failed takes) and the
  floating composer, hidden while a selection shows the bulk bar), `Brief.tsx`. The project's
  sidebar is `ProjectNav` in `features/library/Sidebar.tsx`. The composer's `onMode` switches
  Image/Video in place (store `studioMode`); in a workspace the viewer's hand-offs stay there.
  Cached generation lists are matched by mode and project (`listsGeneration`/`insertGenerations`
  in `api/events.ts`). Export: `GET /api/projects/{id}/export[?folder_id=]` (zip written to the
  media tmp dir, stored uncompressed, deleted after sending; `<slug>/<folder>/<name>`).
- Keyframe then shot (M5.7): `cinema/keyframes.py` — a planned `Shot` (table `shots`; not
  `generations.shot`, which is a ShotSpec) keeps the prompt, spec, video and keyframe models.
  Keyframes are image generations with `shot_id` and `shot_role="keyframe"` at the clip's aspect
  (`keyframe_params_for`); `animate` makes the clip (`shot_role="clip"`) from the approved keyframe
  (and end frame) with the same tokens and spec; `extend` starts a new shot from a clip's last frame
  (`frame_asset`; frame pictures never set `source_generation_id`, since a generation's result is its
  newest asset). `cinema/continuity.py` scores a clip's first and last frames against its pictures
  (block SSIM, `SAME` = 0.75), cached in `shots.checks` when the shot is read. Routes under
  `/api/shots`, plus `POST /api/assets/{id}/frame`. The mock engine animates start and end frames
  (push-in, fade), so offline Auto routes start frames to it. UI: `features/shots/` (`KeyframeFirst`
  in the video composer, `ShotsTray`/`ShotCard` on the Video page and in a workspace); the viewer's
  "Extend from last frame".
- Hardware (M3.1): `framestudio/hardware/` — `HardwareProfile` and tiers in `__init__.py` (GPU tiers
  by dedicated memory with bounds below nominal sizes, Apple tiers by unified memory, tags `rocm`/
  `vulkan`/`apple-unified`, NVIDIA driver floor, `with_tier` for the `hardware_tier` setting);
  `detect.py` reads the machine without PyTorch (nvidia-smi, sysfs, the Windows registry, sysctl;
  PCI inventory adapted from VoiceStudio; never raises); `simulated.yaml` holds the simulated
  machines with the tier each must land in; `service.py` caches detection (`services.hardware`).
  `FRAMESTUDIO_FAKE_HW` = a simulated name or an exported profile JSON; E2E backends always run as
  `desktop-rtx4060-8gb`. `GET /api/hardware`, `framestudio hardware [--json]`, Settings › Machine
  (`features/hardware/`). Detection smoke on a real machine:
  `FRAMESTUDIO_EXPECT_TIER=6gb uv run pytest tests/test_hardware.py -k smoke`.
- Local models (M3.2): `framestudio/local_models/` — `catalog.yaml` (models, variants with
  `vram_gb`/`vram_min_gb`/`experimental_vram_gb`/`ram_gb`/`offload_ram_gb`, engines comfyui/sdcpp/
  llamacpp, accelerators and `experimental_on`, `cpu`, `curated_on`; licenses with `accept`; packs
  with `pick: all|best` and `extras`; `tier_floors`), `files.yaml` (generated by
  `backend/scripts/hf_files.py`: repo, pinned revision, path, ComfyUI folder, bytes, sha256),
  `fit.py` (`rate`: fits/offload/experimental/wont_fit with a reason; Apple gets 70% of unified
  memory; a tier set by hand rates that tier's floor machine via `rated_profile`), `recommend.py`
  (`choose` a variant per model, packs, mode local/hybrid/api_first, provider advice),
  `preflight.py`. Routes `/api/setup/preflight`, `/api/setup/recommendations[?tier=]`,
  `/api/local-models`; UI `features/hardware/Recommendations.tsx` in Settings › Machine. The rule
  test checks every curated variant fits or offloads on its tier's floor machine.
- Model library (M3.4): `local_models/library.py` (`ModelLibrary` = `services.model_library`:
  installs per variant in `model_installs`, complete files in `model_files` (shared files once,
  deleted when no other install uses them), `license_acceptances`; `DownloadJob` on the new
  `download` lane (limit 1) and `VerifyJob` on `cpu`; pause = cancel the job, resume = retry or a
  new job, a restart leaves it paused; disk guard; files under `<data>/models/<folder>/<name>`,
  `local_names` resolves name clashes), `download.py` (segmented ranges with a `.part.done`
  record, per-range retries, SHA-256 in a thread, the token only to huggingface.co/hf.co;
  adapted from VoiceStudio), `fake_hf.py` (`FakeHuggingFace`: resolve → 302 → storage with
  ranges; `drops`, `busy`, `corrupt`, `delay`; requests recorded) and `test_catalog.yaml` (tiny
  test models, only with `FRAMESTUDIO_FAKE_PROVIDERS=1`; `FRAMESTUDIO_FAKE_HF_DELAY` slows them).
  Hugging Face is a connection with an optional token (`optional_key`); starting a download calls
  `connections.allow_download`, which creates it switched on but never overrides "off". Routes
  `/api/local-models[/installs]`, `…/{model}/variants/{variant}/install`,
  `…/installs/{id}/pause|resume|verify`, DELETE `…/installs/{id}`; event `model_install.updated`.
  UI: `features/local-models/ModelLibrary.tsx` (Settings › Models).
- Local engine (M3.3): `framestudio/engines/` — `base.py` (`Engine` protocol: install, start, health,
  run with progress, release, stop; `EngineState`; `GpuLane` = `services.gpu`: a different consumer
  claiming it makes the holder release, the same one keeps its model loaded; work in progress holds
  it with `async with gpu.use(consumer)` (image runs in the ComfyUI/sd.cpp providers and
  `GenerateJob`, each local LLM reply on the GPU) and other claims wait until it ends, so turns are
  taken between jobs, never mid-run), `mock.py`, `jobs.py`
  (`EngineInstallJob` on the download lane). `engines/comfyui/`: `plan.py` (pins: ComfyUI v0.45.0
  and ComfyUI-GGUF commits, Python 3.13, the PyTorch build per profile with its size: cu130 needs
  driver ≥ 580, cu128 for 525–579, cu126 below compute 7.5, rocm7.2, mps, cpu), `flags.py` (flags
  from the profile: NVIDIA = Dynamic VRAM + headroom on ≤ 8 GB + FP8 fast path; AMD/Apple/WSL =
  legacy, `--lowvram` + tiled VAE when small; CPU, Vulkan or a CPU PyTorch = `--cpu`; reading the
  log for the Dynamic VRAM line or the legacy fallback; out-of-memory detection, including Dynamic
  VRAM's "VRAM grow failed"),
  `binding.py` + `templates/*.json` (API-format workflows with `{{name}}` placeholders and node
  roles; GGUF files switch the loader to `UnetLoaderGGUF`), `install.py` (source tarballs through
  the outbound policy, provider `github`; uv for Python and packages; `install.json` written last),
  `engine.py` (`ComfyEngine` = `services.engines["comfyui"]`: supervisor on 127.0.0.1 with a free
  port, HTTP + WebSocket through `net.loopback_client`/`loopback_websocket`, Cancel posts
  `/interrupt`, release posts `/free`; keys and tokens stripped from its environment, HF offline;
  `jit_env`: no C compiler → `TORCH_DISABLE_NATIVE_JIT=1`, else PyTorch 2.14's Triton kernels fail),
  `provider.py` (`ComfyProvider`, id `comfyui`, an engine provider behind `local` (M3.8): builds the
  bound template as an `EngineRun`, `run_variant`; OOM → advice), `fake_server.py`
  (stand-in ComfyUI for the demo and tests; prompts "force out of memory" / "force engine error";
  `FRAMESTUDIO_FAKE_COMFY_STEP_SECONDS`, `…_LEGACY`, `…_INSTALL_SECONDS`). Routes `/api/engines`,
  `…/{id}/install|start|stop|release`, DELETE; event `engine.updated`. UI:
  `features/engines/LocalEngine.tsx` in Settings › Machine. The demo's local catalog adds a tiny
  `z-image-turbo/test-tiny` variant (`test_catalog.yaml` `variants:`). Test helpers:
  `tests/comfy_fixtures.py`; goldens `tests/golden/comfy/`; the real ComfyUI on the CPU:
  `FRAMESTUDIO_REAL_COMFY=1 uv run pytest tests/test_engines_real.py -s` (nightly CI, ~3 GB).
- Local model templates (M3.6): `engines/comfyui/templates/` — `z_image_turbo`, `flux2_klein`
  (distilled, 4 steps), `sdxl`, `flux2_dev`, `wan22_ti2v` (video, optional start picture), `ltx25`
  (two-stage with the latent upscaler, sound; no prompt rewriter), each from Comfy-Org's
  workflow_templates; catalog entries `z-image-turbo`, `flux2-klein-4b`, `sdxl`, `flux2-dev`,
  `wan2.2-ti2v-5b`, `ltx-2.5` (`local_model` + `template`). Binding: `_meta.optional` drops a node
  without its value, `_meta.passthrough` reroutes links to one of its inputs; `placeholders(name)`;
  the provider passes only a template's values (`role_for`: an audio VAE, the upscaler;
  `NEGATIVE_DEFAULTS`; video = 24 fps, `seconds*24+1` frames, 480p drafts or 720p; LTX's first
  pass at half size). The engine collects SaveVideo clips (reported as animated "images"). Goldens
  per catalog model × variant in `tests/golden/comfy/`; `test_engines_real.py` posts every golden
  to the pinned ComfyUI with empty stand-in files (it validates before queueing). Benchmark:
  `framestudio bench <model> --reference <variant> --data-dir …` (`engines/comfyui/bench.py`:
  fresh ComfyUI per variant, cold/warm wall time, s/step, peak VRAM via nvidia-smi, peak RSS,
  block-SSIM to the reference) writes `local_models/benchmarks.yaml`; `pick` chooses the curated
  variant and a test checks the catalog follows it. Pins: `scripts/hf_files.py` refuses masked
  (gated-repo) checksums. Finish (draft locally, finish with the API): `finishDraft` in
  `features/generate/handoffs.ts` and the viewer's `handoff-finish` on clips a local model made.
- First-run setup (M3.5): setting `setup` (pending | skipped | done), decided once at startup by
  `SettingsStore.settle_setup` (done when the library already has assets or with
  `FRAMESTUDIO_SKIP_SETUP=1`, which every E2E backend sets; the wizard specs pass "0"). UI:
  `features/setup/` — `gate.ts` (`needsSetup`; the root route's `RootLayout` sends every page to
  `/setup` while pending and renders `/setup` full-screen with `SetupLayout`), `SetupWizard.tsx`
  (steps welcome, machine, mode, models, connect, download, first; `stepsFor` skips models and
  downloads when hosted-only or nothing is chosen; `packReady` offers only packs whose engine exists;
  per-model variant choice; `firstImageModel` = Auto's best available real model, never a test
  double (`RouteOption.test_double`)). `POST /api/setup/apply` queues the engine install, then each
  chosen variant (`ENGINES_READY`, licenses, 404/409/422/507); recommendations use
  `services.local_catalog`. Re-run from Settings › Machine ("Run setup again"). The offline demo's
  local path picks the `test-tiny` variant (the fake Hugging Face serves only test files).
- Smoke matrix and estimates (M3.7): `local_models/reports.py` (`HwReport` = `hw-reports/<id>.json`,
  id = GPU + tier from `report_id`; runs per variant and size with cold/warm/step seconds, peak VRAM
  and RAM, or the error; `skipped` with reasons; errors `scrub`bed of home folders; `merge` keeps
  variants a new run does not cover; `hw-reports/schema.json` rewritten with
  `uv run python -m framestudio.local_models.reports`). `framestudio smoke [--dry-run] [--models]
[--variants m/v] [--engine] --data-dir …` (`engines/smoke.py`: `matrix` = variants curated for the
  tier on the engine this machine uses for each, a fresh engine per variant, default settings `--runs` times then each other video
  resolution once; shares `timed_run`/`GpuWatch` with `bench.py`). `local_models/timings.py`
  (`services.timings`; reports + `benchmarks.yaml` + `<data>/hw-reports`, or only
  `FRAMESTUDIO_HW_REPORTS` in tests): the closest measurement (same variant > same machine > same
  tier), per-step time scaled by work^k (k from two sizes, else 1), the rest linearly, steps
  linearly, other tiers by `tier_floors[*].speed`, plus load time when not loaded and engine start
  when not running; measurements carry their engine (report schema 2). `engines/local.py`
  `local_estimate` uses it (a rough rule when nothing was measured);
  `VariantFit` carries `verified_on` and `estimate` (UI `features/local-models/VariantFacts.tsx`:
  `VerifiedBadge`, `TimeChip`; `lib/duration.ts`). `tests/test_reports.py` checks committed reports
  (schema, catalog ids, tier, no home paths, the tier's curated variants all covered).
- stable-diffusion.cpp (M3.8): `engines/sdcpp/` — `plan.py` (pinned release `master-1104-5dcfa79`,
  prebuilt zips per OS/backend with GitHub's SHA-256: CPU and Vulkan for Linux and Windows x86-64,
  Metal for Apple Silicon; Vulkan when there is a GPU, CPU otherwise; Linux builds need glibc 2.43
  (Ubuntu 26.04), else no build and a note; `server_args`: 127.0.0.1, `--model-dir <data>/models`
  (the same folders ComfyUI reads), `--backend cpu` without a GPU, auto-fit otherwise),
  `install.py` (zip through the outbound policy, provider `github`, which now allows
  `release-assets.githubusercontent.com`; checksum before unpacking; `safe_unzip`; manifest last),
  `engine.py` (`SdcppEngine` = `services.engines["sdcpp"]`: supervises `sd-server`; a run's workflow
  is `{load: {recipe, models: {slot: "<folder>/<file>"}}, request: <native img_gen body>}`; loads
  through `/sdcpp/v1/models/load` only when the selection changed (= model reuse), polls
  `/sdcpp/v1/jobs/{id}` for "Step n of N", Cancel posts `…/cancel`, release unloads, OOM regex),
  `provider.py` (`SdcppProvider`, id `sdcpp`: catalog `sdcpp:` block = built-in recipe, folder→slot,
  sampler/scheduler/CFG/shift like the ComfyUI template; sizes rounded to the recipe's multiple),
  `fake_server.py` (stand-in; `FRAMESTUDIO_FAKE_SDCPP_STEP_SECONDS`, `…_INSTALL_SECONDS`).
  Catalog entries for local models use provider `local`: `engines/local.py` `LocalEnginesProvider`
  picks engine + variant per machine (`options`/`choose`: runnable now, then verified on that engine
  for the tier in a report, curated, rating, `ENGINE_PREFERENCE` per accelerator in
  `local_models/__init__.py` (ComfyUI on CUDA/ROCm/MPS, sd.cpp on CPU/Vulkan), larger on a GPU and
  lighter on the CPU). Variants may have `engine_files` (sd.cpp cannot read ComfyUI's mixed-FP8
  Qwen3 encoder: it gets the BF16 one); the library downloads `files_here` (the files of the engine
  `fit.engine_here` picks). `HardwareProfile.cpu` names the processor (CPU-only report ids).
  Tests: `tests/test_sdcpp.py` (plans, installer with a fake GitHub, engine on the stand-in, goldens
  `tests/golden/sdcpp/`, router table for cpu/vulkan/apple/cuda), `tests/contracts/test_engine_contract.py`
  (mock, ComfyUI and sd.cpp stand-ins), contract harness `sdcpp`, `e2e/sdcpp-browser.spec.ts`; the
  real CPU build with a tiny SDXS checkpoint: `FRAMESTUDIO_REAL_SDCPP=1 uv run pytest
tests/test_sdcpp_real.py -s` (nightly CI on ubuntu-26.04, ~710 MB).
- Tool registry (M6.1): `framestudio/tools/` — `base.py` (`Tool`: name, LLM-facing description,
  permission `read`/`write`/`spend`, Pydantic input/output, async `run(ctx, args)`, `estimate` for
  spend tools; `ToolContext` (services, `project_id`, caller, `allowed` classes, `ask` for
  `ask_user`); `Registry.invoke` validates, checks the class and the project, translates service
  errors into `ToolError` (kinds → HTTP in `HTTP_STATUS`); `llm_schema` inlines `$ref`s and drops
  title/default/min/maxLength so OpenAI strict, Claude and Gemini all take it), tools in
  `library_tools.py`, `element_tools.py`, `generate_tools.py` (free-form params are a
  `[{name, value}]` list: strict schemas forbid open objects), `story_tools.py`; `registry()` is
  the one list. Inside a project a call sees that project and the global library only. REST:
  `GET /api/tools`, `POST /api/tools/{name}[?project_id=]`, `…/{name}/estimate`. Schema snapshot:
  `tests/golden/tools/schemas.json` (`FRAMESTUDIO_UPDATE_GOLDEN=1`). Tool names must not clash with
  helper keyword args in tests: helpers take the tool name positional-only.
- Storyboard (M6.1, M6.5): `cinema/storyboard.py` — `scenes` table + shots' `scene_id`/`position`/
  `notes`/`duration` (migration 0017); `ShotList` is the Director's structured output;
  `write_shot_list` (replace keeps shots that have pictures outside the scenes), shot status
  `planned` (no keyframes) and `approved` (keyframe chosen, no clip); batches
  `make_keyframes`/`animate_shots` with `estimate_*` (`BatchEstimate`), `approve_keyframe`,
  `reject_keyframe` (picture to the trash; rejected keyframes drop out of `shot_out`), `reorder`,
  `clip_params` (planned length clamped to the video model). REST in `api/storyboard_api.py`
  (`/api/projects/{id}/storyboard[/order|/keyframes|/animate][/estimate]`, `/api/shots/{id}/
approve|reject`; `PATCH /api/shots/{id}` edits prompt, notes, duration, spec). Event
  `storyboard.updated`. UI `features/storyboard/` (`StoryboardView` in the workspace's storyboard
  tab, `BatchButton` prices before starting, `RoughCut` = clips, else approved keyframes as
  stills, played by a pure `step` reducer).
- Director (M6.2): `director/` — tables `director_sessions`/`director_messages`/
  `director_tool_calls` (migration 0018); `runtime.py` `Director` (= `services.director`): the loop
  is a function of the stored conversation (last message user → ask the model; assistant with
  calls → settle them: reads run together, writes in order, spend estimated then `approval`
  (or run with `auto_approve` within the session budget: US$ and GPU minutes), `ask_user` →
  `question`; then a results message), so it stops anywhere and resumes; `waiting` sessions run no
  task; shutdown leaves `running` sessions to resume at start, where an interrupted write/spend
  call ends as an error (never repeated) and reads run again. A new message declines open
  approvals. Images go to the model by asset id (`view_image`, attached pictures).
  `context.py` (system prompt + project context: brief, elements, storyboard, recent assets;
  compaction summarizes older messages past `compact_at` chars, cutting at a typed user message),
  `store.py` (rows ↔ LLM messages; consecutive user messages merged), `api/director_api.py`
  (`/api/director/sessions…`, `/messages`, `/cancel`, `/retry`, `/calls/{id}/approve|answer`,
  `/skills`); events `director.updated`, `director.delta` (streamed text). Reasoning summaries:
  `ChatRequest.reasoning_summary` (OpenAI `summary: auto`, Gemini `include_thoughts`),
  `llm.base.reasoning_text(native)` → a `reasoning` part (shown, never sent back). Offline:
  `director/demo.py` is what `FakeLLM(default=demo)` answers when Director tools are offered
  (recognised by `use_skill`): read → elements from script names → shot list → two questions →
  `make_keyframes` → look; "animate" → `animate_shots`. UI `features/director/` (`DirectorPanel`
  in the workspace, cards in `cards.tsx`, numbered reply lines = prompt cards, `parts.ts`, store
  with streaming text).
- Skills (M6.4): `director/skills.py` + bundled `director/skills/*.md` (front-matter name, title,
  description, inputs, tools, evals; body = instructions); user skills in `<data>/skills/` win on
  a name; bad files are reported, not fatal. `/name` at a word start in a Director message (only
  known skills) becomes a `skill` part; the Director can also call `use_skill`. Active skills add
  their instructions to the system prompt and narrow the offered tools (plus `ask_user`, `use_skill`
  and tools already used in the conversation); calls outside them fail as `forbidden`.
- Director evals (M6.6): `director/evals.yaml` (15 tasks with setup, expected/forbidden tools and
  effect checks) + every skill's evals; `director/evals.py` runs each in a throw-away in-process
  app on the mock engine (only the language model costs money), answers questions with the first
  option, auto-approves within budget, scores tool validity, required calls, schema-valid shot
  lists, effects and finishing. `framestudio director-evals --model provider/model` (key in
  `FRAMESTUDIO_LIVE_<PROVIDER>_KEY`, `--budget`), `--model offline` for the scripted model,
  `--table`; results in `director/eval_results/*.json`.
- Offline Director (M6.7): `engines/llamacpp/` — `plan.py` (pinned release `b12360` = llama.cpp
  v1.0.0, archives with GitHub's SHA-256: Linux x64 CPU/Vulkan + arm64 CPU (tar.gz), Windows x64
  CPU/Vulkan (zip), macOS arm64 (Metal); the build follows the GPU (Vulkan/Metal whenever there is
  one, it also runs on the CPU), the place follows the `llm_placement` setting (`auto` = CPU on tiers
  cpu/6gb/8gb/apple-8gb so the GPU stays free, GPU elsewhere; or `cpu`/`gpu`); `server_args`:
  127.0.0.1, `--jinja` (the model's own tool calling), `-c 16384`, `-np 1`, `--no-ui`, `--mmproj`;
  GPU = `--fit on` with no `-ngl` (llama.cpp places the layers that fit in free memory, the rest on
  the CPU), CPU = `--device none -ngl 0`), `install.py` (`safe_untar` keeps only relative
  sibling symlinks that end in a file, e.g. `libllama.so -> .so.1 -> .so.1.0.0`; zips via sd.cpp's
  `safe_unzip`), `engine.py` (`LlamaEngine` = `services.engines["llamacpp"]`: one model per
  `llama-server`; `serving(choice)` is the context for one request: on the GPU it holds the GPU lane
  (`GpuLane.use`), then `ensure` starts or restarts the server (another model, or the placement
  changed); release = stop when it was started on the GPU; `where` = the CPU while a CPU-only build
  is installed, `outdated` when the GPU is wanted and the build is the CPU one (install replaces it:
  `start_engine_install` allows it, `EngineOut.outdated`, "Install again"); `installed_llms` =
  catalog `kind: llm` variants for llamacpp with files on disk; `run` refuses generations),
  `fake_server.py` (OpenAI-style stand-in: answers the tool-call
  check's cases correctly, else like `llm/fake.py: demo`; `FRAMESTUDIO_FAKE_LLAMA_SLOPPY`,
  `…_DELAY`, `…_INSTALL_SECONDS`). `llm/local_api.py` (`LocalLLM`, provider `local`: OpenAI chat
  format over `net.loopback_client`, streamed tool-call deltas reassembled, unparsable arguments
  kept as `unparsed_arguments` so the tool refuses them; only models that passed the check are
  listed/served, `unchecked=True` for the check itself). `director/toolcalls.py` (50 single-turn
  cases, two per tool; valid = a call with real tools and schema-valid arguments; pass = 90%;
  results in `<data>/director-checks/` or bundled `director/eval_results/toolcalls/`),
  `llm/local_check.py` (`ToolCheckJob` `llm.toolcheck` on the cpu lane; `/api/llm/local`,
  `POST /api/llm/local/{model}/check`). The registry adds `local` once llama.cpp is installed;
  automatic picks it last (after hosted providers). CLI: `framestudio director-evals --toolcalls
--model local/<model> --data-dir …` (and evals with `--model local/<model>`). UI:
  `features/llm/LocalModelsSection.tsx` (Settings › Language models › This computer: the tool-call
  check, "Runs on" Automatic/CPU/GPU when there is a GPU, each model's GPU fit from the catalog's
  `vram_gb` via `fit.rate`, "Install the GPU build" when outdated); setup offers
  the Offline Director pack (`READY_ENGINES` / `ENGINES_READY` include llamacpp). The demo's
  local catalog adds `qwen3-vl-4b/test-tiny`.
- LLM contract fixtures: `backend/tests/contracts/fixtures/llm/<provider>/<case>.json`, synthetic
  until recorded (`uv run python -m tests.contracts.llm_wire` rewrites synthetic ones). Live runs:
  `LIVE_API=1 FRAMESTUDIO_LIVE_<PROVIDER>_KEY=… uv run pytest tests/contracts` (paid);
  add `FRAMESTUDIO_RECORD=1` to save the answers as fixtures.
- Migrations run with SQLite foreign keys off (batch rebuilds would otherwise cascade); FTS tables
  are outside the ORM (`migrate.UNMANAGED_PREFIXES`).
- Events: the SSE endpoint subscribes before streaming; the UI refetches on (re)connect with
  `refresh()` (cancel in-flight, then invalidate). Use `refresh`/`invalidateLibrary`, not a bare
  `invalidateQueries`, after changes: an invalidation joins a first fetch already in flight.
  Likewise, an event applied with `setQueryData` while a fetch is in flight must restart that fetch
  (see the `generation.updated` handler), or the older read overwrites it.
- E2E runs against built artifacts; `e2e/global-setup.ts` rebuilds `ui`/`desktop` when sources
  are newer than the build (`FRAMESTUDIO_E2E_REBUILD=1` forces it).
- Composer (`ui/src/features/generate/`): controls come from `/api/models` parameter specs;
  `params.ts` mirrors `validate_params` in `backend/framestudio/catalog` (rules, defaults, value
  checks): change both together. Estimates and problems come from `POST /api/generations/estimate`.
  The prompt box is Lexical (`PromptEditor.tsx`); jsdom cannot type into it, so unit tests set the
  draft through the store (or drive the editor through `__lexicalEditor`) and E2E types for real.
- `ui/src/`: `app/` (shell, router, palette, theme), `features/` (auth, jobs, generate, status,
  `library/`: pure layout and selection, Gallery, AssetCard, AssetViewer, LibraryView, Sidebar),
  `pages/`, `api/` (generated types, client, SSE bridge), `components/ui/` (shadcn-style).
- `desktop/src/`: `config.ts` (pure, tested), `backend.ts` (spawn/attach), `main.ts`, `preload.ts`.
