# FrameStudio

A local-first studio for AI images and video: projects, a media library, elements referenced by
`@handle`, cinema controls and an AI Director. Open models run on your machine through local
engines; hosted models (OpenAI, Claude, Gemini, Nano Banana, Seedance) run with your own keys.
Nothing leaves the machine unless you connect a provider or start a download.

**Status:** milestones M0 (skeleton) and M1 (library) of the
[build plan](https://claude.ai/artifact/1KprF7PcfuMVMvEaSicamN) are done. Generation runs on a mock
engine; real models arrive with M2 (hosted) and M3 (local). What works today:

- **Library:** import by button, drag and drop or paste; files are recognised by content (images,
  video, audio), deduplicated, and get WebP thumbnails, video posters, hover previews and audio
  waveforms. Damaged and unsupported files are refused with a reason.
- **Projects and folders:** projects with a cover, a brief and their own folders; coloured global
  folders; move assets in bulk or by dragging them onto a folder; trash with restore.
- **Studio** (M5.6): the Studio home has a large composer (Generate there starts a project named
  after the prompt, or adds to the one you pick) above your projects. A project opens as a
  workspace: its pages (assets, brief, settings, elements), tools (Storyboard, Canvas, Director),
  folders and trash on the left; the asset grid with takes in progress and a floating composer
  (Image and Video in one, with the cinema chips) in the middle; the Director's panel on the right.
  Export downloads the project as a zip: a folder named by its slug, a subfolder per folder, and
  the brief.
- **Gallery:** masonry or square grid, card size, split by date, filters (type, model, dates, liked,
  downloaded), range selection; virtualized, so 10,000 assets scroll smoothly.
- **Search:** full text over prompts, file names, captions and notes (accent-insensitive, works for
  Chinese, Japanese and Korean), with tokens such as `type:video`, `is:liked`, `after:2026-11-01`.
- **Viewer:** zoom and pan, frame stepping, filmstrip, notes, like, download, copy, move, reveal in
  folder (desktop), deep links.

## Quick start

You need [Bun](https://bun.sh), [uv](https://docs.astral.sh/uv/) and, for video, `ffmpeg` on `PATH`.
No GPU and no API keys are needed for anything in M0.

```sh
bun run setup      # JS + Python dependencies, the Electron binary, a first build
bun run dev        # backend + UI with hot reload + the desktop window
bun run dev:web    # the same without the window; open the printed link in a browser
bun run start      # the built app, as an installed copy runs (per-user data directory)
```

`bun run dev` keeps its data in `.data/`, apart from the per-user data directory
(`~/.local/share/FrameStudio`, `~/Library/Application Support/FrameStudio`,
`%LOCALAPPDATA%\FrameStudio`). Set `FRAMESTUDIO_DATA_DIR` to use another folder.

The backend also runs on its own, for example on a machine with a bigger GPU:

```sh
cd backend
uv run framestudio serve --host 0.0.0.0   # binding beyond loopback turns remote access on
uv run framestudio token --url            # sign-in link for a browser
```

## How it fits together

```
ui/        React 19 + Vite + Tailwind 4, TanStack Router and Query, typed API client
desktop/   Electron shell: a window on the UI the backend serves, nothing more
backend/   FastAPI on uv: SQLite + Alembic, job queue, events, media store, engines
e2e/       Playwright: the Electron app (spawn and attach modes) and a Chrome smoke run
scripts/   dev, start and setup commands (plain Node, any OS)
```

- **The backend serves the UI** over HTTP (plan decision D9). Electron only opens a window on it,
  so the same UI works in a browser and the backend can run on another machine.
- **Every API request is authenticated** (D10): a per-install token, sent as
  `Authorization: Bearer …` by scripts or as an HttpOnly `SameSite=Strict` cookie by the UI.
  `Host` and `Origin` are checked on every request, so other websites and DNS rebinding cannot
  reach the API. The server binds to 127.0.0.1 unless remote access is turned on.
- **Jobs** run in a persistent queue with a serial GPU lane and a concurrent network lane. Remote
  (paid) tasks store the provider's task ID before the first poll and resume after a restart
  instead of being submitted twice; local jobs that were cut off become "interrupted".
- **Events** stream to the UI over Server-Sent Events, with replay after reconnects.
- **Media** is content-addressed (`media/ab/cd/<sha256>.<ext>`) and served with range requests.
- **Hosted providers** (OpenAI, Anthropic, Google, BytePlus) are connected in Settings ›
  Connections with your own keys. A key is checked with the provider before it is saved, then
  kept by the backend only: in the OS keyring, or in `secrets.enc` (encrypted, tied to this
  machine) where there is none. `FRAMESTUDIO_SECRETS=file` forces the file. Each provider can
  reach only its own hosts, only while its connection is on, and a monthly cap per provider stops
  hosted requests once the estimated spend reaches it.
- **Language models** (Claude, OpenAI, Gemini) help with prompts: Enhance rewrites a rough
  prompt and shows the diff, with one-click undo. Describe image adds captions and tags so the
  library can be searched by what pictures show; it sends a downscaled copy of each picture to the
  model, so it is off until you turn it on per project (or for the library in Settings).
- **Hosted image and video**: Nano Banana (Google) for stills and edits with reference images,
  Seedance (BytePlus) for clips with sound from text, a start frame, start and end frames, or
  reference images. Paid tasks show their estimated cost before Generate and count against the
  monthly cap. fal.ai adds a second route: search its catalog in Settings › Connections and add a
  model; its settings and price are read from fal. Auto picks the best available model for what
  you give it, and the viewer hands results on (Recreate, Use as reference, Turn to video).
- **Elements** (M4, under way): characters, locations and props with a handle (`@maya-ortiz`),
  a description, custom properties and pictures or clips from the library (the first is the
  primary), global or per project, in folders, with Draft and Ready status. Export them as CSV or
  as a zip with their media, and import that into another library or project. In the prompt box,
  typing `@` suggests elements with their pictures and puts them in as chips; pasted prompts get
  chips too, and handles that name no element are flagged. Each model gets elements in the form it
  can use: their pictures as reference images (Nano Banana, Seedance), one input picture
  (image-to-image models), or their names and descriptions in words; Preview in the composer shows
  exactly what will be sent. One picker adds references from recent work, uploads, generations,
  liked pictures or elements (or a new element made on the spot), counting against the model's
  real limit.
  From one photo, an element can generate its own character sheet, location set, prop turnaround or
  turntable clip; the results are added to it as they finish.
- **Cinema controls** (M5, under way): a shot description (film genre, era and pace; camera body,
  lens, focal length and aperture; ordered camera moves, also typed as `#dolly-in`; palette;
  lighting) is compiled into each model family's own prompt: plain sentences for Nano Banana,
  camera movement first for Seedance, tags and a negative prompt for diffusion models. Preview
  shows the result by section, and Settings shows which controls each model actually follows,
  measured with fixed-seed A/B pairs (hosted models are measured with your keys, within a budget).
  Film and Camera chips above the prompt open the pickers: carousels for genre, era and pace,
  dials for camera body, lens, focal length and aperture, all usable from the keyboard.
  Camera moves (about thirty, from dolly in to bullet time) go into the prompt as ordered chips,
  from the Moves picker or by typing `#`, and are worded per model (Seedance gets its own camera
  verbs).
  Palettes: presets, saved palettes, or a new one made from any picture (its main colours, worded
  for the prompt); a palette can also grade a picture or clip, as a copy, at a chosen strength.
  Lighting: presets (silhouette, practicals, window, …) or your own rig of up to four lights placed
  on a 3D sphere around a lit head (direction, height, colour, brightness, softness, plus ambient
  fill). The rig is turned into lighting words for the prompt and can be saved as a preset.
  Keyframe first: in Video mode, Generate can make keyframe stills from the prompt and its cinema
  settings (at the clip's aspect ratio); choose one (and an end frame, where the model takes one)
  and Animate makes the clip from it with the same settings. Each clip is checked to open on its
  keyframe and close on its end frame; a finished clip can be extended from its last frame.
- **Your machine** (M3.1): Settings › Machine shows what local models will run on (NVIDIA CUDA,
  AMD ROCm, Apple Metal, Vulkan or the CPU), the GPU's memory, compute capability and driver, RAM,
  free disk and the tier models are chosen for (`cpu`, `6gb` … `32gb+`, `apple-8gb` …
  `apple-64gb+`), which can be set by hand. `framestudio hardware` prints the same.
- **Local model recommendations** (M3.2): a catalog of local models (Z-Image Turbo, FLUX.2 klein
  and dev, SDXL, Qwen-Image-Edit, Wan 2.2 5B, LTX-2.5, small tools, offline language models) in
  their variants (GGUF levels, BF16), each file pinned with its size and checksum. Every variant
  is rated for your machine (fits, offload, experimental, won't fit, with the reason), and packs
  (Image starter, Edit tools, Image quality, Video drafts, Offline Director) are preselected per
  tier; machines where nothing fits get a hosted-first preset. Settings › Machine shows it.
- **Model library** (M3.4): Settings › Models lists every local model and variant with its size,
  fit and license. Downloads come from Hugging Face only when you start one, in parallel byte
  ranges that resume after a pause, a dropped connection or a restart, and are checked against
  their SHA-256 before use; files shared between variants are kept once. Models whose license
  limits use must be accepted first (a filter shows only commercially usable ones); a Hugging Face
  token, for gated models, goes in Settings › Connections. The offline demo has tiny test models.
- **Local engine** (M3.3): Settings › Machine installs ComfyUI when you ask (pinned to v0.45.0, in
  its own Python environment, with the PyTorch build for your GPU and driver; the card shows the
  download size first, about 7.5 GB on NVIDIA). It starts on demand, listens on this computer only,
  and is started with flags for your machine: on NVIDIA it uses ComfyUI's Dynamic VRAM and warns
  if it fell back to the legacy loader. Z-Image Turbo (local) then appears in the composer once a
  variant is downloaded, with live progress and Cancel. The model stays loaded between runs and
  is unloaded when another app claims the GPU (or with Free GPU memory); running out of GPU
  memory suggests a smaller variant. The offline demo runs a stand-in ComfyUI.
- **Local models** (M3.6): Z-Image Turbo, FLUX.2 klein 4B, SDXL and FLUX.2 dev for stills, Wan 2.2
  5B (480p drafts or 720p, from text or a start picture) and LTX-2.5 (with sound) for clips, each
  following Comfy-Org's workflow and checked against the pinned ComfyUI. Which variant a tier gets
  is measured, not assumed: `framestudio bench <model>` times each variant on your machine (cold and
  warm, per step, GPU memory, RAM, closeness to full precision) and the catalog follows the
  results; on the RTX 3060 Laptop, Comfy-Org's INT8 Z-Image makes a 1024×1024 still in 13 s,
  twice as fast as GGUF. A clip drafted locally can be finished with a hosted model in one click
  (Finish, in the viewer): its first frame, prompt and cinema settings go to Seedance.
- **Measured estimates** (M3.7): `framestudio smoke` runs every variant suggested for your
  machine's tier and writes a hardware report (`hw-reports/`, one per GPU and tier; see its
  README to contribute one). Variants then show where they were verified ("Verified on 6 GB GPU")
  and how long the model's default generation takes here ("~13 s a picture"), and the composer's
  estimate for a local model is scaled from the closest measurement to the size, length and steps
  asked for, including the model's load and the engine's start when needed. On the RTX 3060
  Laptop, Wan 2.2's time per step grows 2.8× from 480p to 720p for 2.3× the pixels (a 2-second
  clip: 2 minutes at 480p, 5.6 at 720p); tiers without a report get times scaled from one that has.
- **stable-diffusion.cpp** (M3.8): a second local engine for the machines ComfyUI suits least:
  CPU-only computers, AMD and Intel GPUs through Vulkan, and Apple Silicon if it proves faster
  there. Settings › Machine installs the pinned prebuilt build for the machine (a few tens of MB
  from GitHub, checked against its checksum); it reads the same model folders as ComfyUI. The
  composer is unchanged: "Z-Image Turbo (local)", FLUX.2 klein and SDXL run on whichever engine
  suits the machine, and a hardware report that verified a variant on one engine for the tier
  decides. On the RTX 3060 Laptop used as a CPU-only machine (Ryzen 7 5800H), FLUX.2 klein made a
  1024×1024 still in under 8 minutes on the CPU alone.
- **First-run setup** (M3.5): a fresh installation opens a short wizard: what stays private, what
  this machine can run (with fixes for what holds it back), local, hosted or both, the model packs
  for its tier (sizes, licenses, a variant per model), provider keys, background downloads and a
  first image, opened in the viewer. It can be skipped, and run again from Settings › Machine; the
  app stays usable while downloads continue.
- **Test doubles ship with the product** (D8): the mock engine, a hosted "Mock cloud" model,
  fake local and remote jobs, a scripted fake LLM, a stand-in ComfyUI, and offline key checks
  (`FRAMESTUDIO_FAKE_PROVIDERS=1`, where keys starting `fs-test-ok` pass).

## Development

```sh
bun run lint        # ruff + eslint + prettier
bun run typecheck   # tsc for ui/ and desktop/
bun run test        # pytest (backend) + vitest (ui, desktop)
bun run test:e2e    # Playwright; builds ui/ and desktop/ when missing
bun run api:gen     # after changing the API: regenerate ui/src/api/{openapi.json,schema.d.ts}
```

Schema changes ship with an Alembic migration in `backend/framestudio/db/migrations/versions/`;
a test fails when the models and migrations disagree, and another when the committed OpenAPI
snapshot is stale.

**Linux and Chromium's sandbox.** Ubuntu 24.04 and later restrict unprivileged user namespaces, and
an Electron installed by a package manager has no root-owned `chrome-sandbox` helper, so Electron
refuses to start. The dev, start and test commands detect this and run Electron with
`--no-sandbox`, printing the command that enables the sandbox instead
(`sudo chown root:root …/chrome-sandbox && sudo chmod 4755 …/chrome-sandbox`). Packaged builds
(milestone M10) install the helper or an AppArmor profile.

## License

AGPL-3.0-only. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
