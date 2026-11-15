# Hardware reports

How FrameStudio's local models run on real machines (plan steps M3.7, M3.8). Each file is one
machine: for every model variant curated for its tier, on the engine that machine runs it with
(ComfyUI or stable-diffusion.cpp), the time of the first generation in a fresh engine
(loading the model included) and of the ones after, seconds per sampler step, peak GPU memory
and peak RAM, or the error it stopped with; and which curated variants were not run, with the
reason.

FrameStudio reads them for two things:

- **Verified-on badges**: Settings › Models, the setup wizard and the recommendations show where
  a variant has run ("Verified on 6 GB GPU").
- **Choosing the engine**: when a report verified a variant on one engine for the machine's tier,
  that engine runs it there (otherwise ComfyUI on NVIDIA, AMD with ROCm and Apple, and
  stable-diffusion.cpp on CPU-only and Vulkan machines).
- **Time estimates**: the composer's estimate for a local model, and each variant's "~13 s a
  picture", start from the closest measurement (the same variant before another format of the
  model, this machine before another of its tier, this tier before another one) and scale it to
  the size, length and steps asked for. A measurement from another tier is scaled by the tiers'
  speeds (`tier_floors` in `backend/framestudio/local_models/catalog.yaml`) until that tier has
  a report of its own. `backend/framestudio/local_models/timings.py` has the details.

## Adding a report

On the machine, with FrameStudio's local engine installed and the variants curated for its tier
downloaded (Settings › Models marks them "Suggested here"):

```sh
cd backend
uv run framestudio smoke --dry-run --data-dir <data folder>   # what would run, and what is missing
uv run framestudio smoke --data-dir <data folder>             # runs it; writes hw-reports/<id>.json
```

The id is the GPU's name and the tier, such as `rtx-3060-laptop-gpu-6gb` (the processor's name on
a CPU-only machine, such as `ryzen-7-5800h-cpu`). `--engine comfyui|sdcpp` runs every variant on
one engine instead of the one the machine would pick. Running it again
replaces the variants it covers and keeps the rest; `--models` limits it to some models,
`--variants model/variant,...` runs exactly those (curated or not). Each variant runs twice at
the model's default settings (`--runs` changes it: the first run loads the model); a video model
then runs once at each other resolution, which shows how the time per step grows with the size.
Close other programs that use the GPU first. The pictures and clips are kept in
`<data folder>/smoke` to look at.

A report names the GPU, its driver, the OS and the RAM, and nothing about you: errors have home
folders replaced by `~`. Check the file before sending it. `schema.json` is the format
(`uv run python -m framestudio.local_models.reports` rewrites it); `backend/tests/test_reports.py`
checks every report against it and that each covers its tier's curated variants.

`source` says where it comes from: `test-machine` (the project's own), `rented` (a cloud GPU) or
`community` (someone's machine, the default).
