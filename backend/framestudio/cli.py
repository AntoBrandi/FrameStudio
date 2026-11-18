"""``framestudio`` command line: serve, print the token, export the OpenAPI schema."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path

from framestudio import __version__


def _apply_env(args: argparse.Namespace) -> None:
    """Pass CLI flags to Config through the environment, so uvicorn's reload
    worker (a separate process) sees the same configuration."""
    if getattr(args, "data_dir", None):
        os.environ["FRAMESTUDIO_DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())
    if getattr(args, "port", None) is not None:
        os.environ["FRAMESTUDIO_PORT"] = str(args.port)
    if getattr(args, "host", None):
        os.environ["FRAMESTUDIO_HOST"] = args.host
    if getattr(args, "dev", False):
        os.environ["FRAMESTUDIO_DEV"] = "1"


def _watch_stdin(server: object) -> None:
    """Stop when the parent closes our stdin (the desktop shell exited)."""

    def watch() -> None:
        try:
            while sys.stdin.buffer.read(1024):
                pass
        except (OSError, ValueError):
            pass
        server.should_exit = True  # type: ignore[attr-defined]

    threading.Thread(target=watch, name="stdin-watch", daemon=True).start()


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from framestudio.app import resolve_bind_host
    from framestudio.config import Config

    _apply_env(args)
    config = Config()
    host = resolve_bind_host(config)
    os.environ["FRAMESTUDIO_HOST"] = host
    url_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host  # noqa: S104
    print(
        f"FrameStudio {__version__} backend on http://{url_host}:{config.port}/ "
        f"(data: {config.data_dir})",
        flush=True,
    )
    print(
        "Sign in from a browser with the link from: framestudio token --url",
        flush=True,
    )
    uv_config = uvicorn.Config(
        "framestudio.app:create_app",
        factory=True,
        host=host,
        port=config.port,
        log_level=args.log_level,
        server_header=False,
        proxy_headers=False,
        timeout_graceful_shutdown=3,
    )
    if args.reload:
        uvicorn.run(
            "framestudio.app:create_app",
            factory=True,
            host=host,
            port=config.port,
            reload=True,
            reload_dirs=[str(Path(__file__).resolve().parent)],
            log_level=args.log_level,
            server_header=False,
            proxy_headers=False,
            timeout_graceful_shutdown=3,
        )
        return 0
    server = uvicorn.Server(uv_config)
    if args.exit_on_stdin_eof:
        _watch_stdin(server)
    server.run()
    return 0


def cmd_token(args: argparse.Namespace) -> int:
    from framestudio.config import Config
    from framestudio.paths import DataPaths
    from framestudio.security import load_or_create_token, write_new_token

    _apply_env(args)
    config = Config()
    paths = DataPaths(config.data_dir).ensure()
    token = write_new_token(paths.token) if args.rotate else load_or_create_token(paths.token)
    if args.rotate:
        print("New token written. Restart the backend to use it.", file=sys.stderr)
    if args.url:
        print(f"http://127.0.0.1:{config.port}/auth/login?token={token}")
    else:
        print(token)
    return 0


def build_openapi() -> dict[str, object]:
    from framestudio.app import create_app
    from framestudio.config import Config

    with tempfile.TemporaryDirectory(prefix="framestudio-openapi-") as tmp:
        app = create_app(Config(data_dir=Path(tmp), token="x" * 43, ui_dist=Path(tmp) / "ui"))
        schema = app.openapi()
        app.state.services.db.dispose()
        return schema


def cmd_openapi(args: argparse.Namespace) -> int:
    text = json.dumps(build_openapi(), indent=2, sort_keys=True) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


def cmd_catalog(args: argparse.Namespace) -> int:
    from framestudio.catalog import CatalogError, load_catalog

    try:
        catalog = load_catalog(Path(args.dir)) if args.dir else load_catalog()
    except CatalogError as exc:
        print(exc, file=sys.stderr)
        return 1
    for model in catalog.all():
        print(f"{model.id:24} {model.runtime:5} {', '.join(model.modes):12} {model.license.name}")
    return 0


def cmd_previews(args: argparse.Namespace) -> int:
    """Make the cinema pickers' preview artwork through a running backend."""
    import httpx2

    from framestudio.cinema import previews as pv
    from framestudio.config import Config
    from framestudio.net import backend_client
    from framestudio.paths import DataPaths
    from framestudio.security import load_or_create_token

    logging.getLogger("httpx2").setLevel(logging.WARNING)
    out_dir = Path(args.out) if args.out else pv.PREVIEW_DIR
    if args.pick:
        family, _, term = args.pick[0].partition("/")
        try:
            print(pv.pick(out_dir, family, term, int(args.pick[1])))
        except pv.PreviewRunError as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    _apply_env(args)
    config = Config()
    token = load_or_create_token(DataPaths(config.data_dir).ensure().token)
    manifest = pv.load_manifest()
    candidates = args.candidates or manifest.candidates
    families = args.families.split(",") if args.families else None
    try:
        jobs = pv.plan(manifest, families)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    base = args.url or f"http://127.0.0.1:{config.port}"
    with backend_client(base, token) as api:
        try:
            api.get("/api/health").raise_for_status()
        except httpx2.HTTPError:
            print(f"No FrameStudio backend at {base}: start it first.", file=sys.stderr)
            return 1
        if args.dry_run:
            total, problems = pv.estimate(api, jobs, candidates)
            counts: dict[str, int] = {}
            for job in jobs:
                counts[job.family] = counts.get(job.family, 0) + 1
            for family, count in counts.items():
                kind = manifest.families[family].kind
                model = manifest.video_model if kind == "video" else manifest.image_model
                print(f"{family:10} {count:3} choices × {candidates} {kind:5}  {model}")
            print(f"Total: {len(jobs) * candidates} generations, about ${total:.2f}.")
            for problem in problems:
                print(f"  cannot make: {problem}", file=sys.stderr)
            return 0
        try:
            made = pv.run(api, jobs, candidates=candidates, budget_usd=args.budget, out_dir=out_dir)
        except pv.PreviewRunError as exc:
            print(exc, file=sys.stderr)
            return 1
    print(f"Installed {len(made)} previews in {out_dir}.")
    return 0


def describe_profile(profile: object) -> str:
    """A few lines about a hardware profile, for people."""
    from framestudio.hardware import HardwareProfile

    assert isinstance(profile, HardwareProfile)
    lines = []
    if profile.gpu is not None:
        gpu = profile.gpu
        details = [profile.accelerator.upper()]
        details.append(
            f"{profile.vram_gb:g} GB unified" if profile.unified_memory else f"{gpu.vram_gb:g} GB"
        )
        if gpu.compute_capability:
            details.append(f"compute {gpu.compute_capability}")
        if gpu.fp8:
            details.append("FP8")
        if gpu.driver:
            ok = {True: "", False: " (too old)", None: ""}[profile.driver_ok]
            details.append(f"driver {gpu.driver}{ok}")
        lines.append(f"GPU:     {gpu.name} · {' · '.join(details)}")
    else:
        lines.append("GPU:     none the local engines can use (CPU only)")
    for other in profile.gpus:
        if other is not profile.gpu and other != profile.gpu:
            lines.append(f"         also {other.name} (not used)")
    system = f"{profile.os_version or profile.os} ({profile.arch})" + (
        " under WSL" if profile.wsl else ""
    )
    lines += [
        f"RAM:     {profile.ram_gb:g} GB",
        f"Disk:    {profile.disk_free_gb:g} GB free for models",
        f"System:  {system}",
    ]
    tier = profile.tier + (
        f" (set by hand; detected {profile.detected_tier})" if profile.tier_overridden else ""
    )
    lines.append(f"Tier:    {tier} · tags {', '.join(profile.tags)}")
    if profile.source != "detected":
        lines.append(f"Source:  simulated ({profile.source})")
    lines += [f"Note:    {note}" for note in profile.notes]
    return "\n".join(lines)


def cmd_hardware(args: argparse.Namespace) -> int:
    from framestudio.config import Config
    from framestudio.db import migrate
    from framestudio.db.session import Database
    from framestudio.hardware.service import HardwareService, UnknownProfileError
    from framestudio.paths import DataPaths
    from framestudio.settings import SettingsStore

    _apply_env(args)
    config = Config()
    paths = DataPaths(config.data_dir).ensure()
    db = Database(paths.database)
    migrate.upgrade(db)
    try:
        service = HardwareService(paths.root, SettingsStore(db), config.fake_hw)
    except UnknownProfileError as exc:
        print(exc, file=sys.stderr)
        return 2
    profile = service.profile()
    print(profile.model_dump_json(indent=2) if args.json else describe_profile(profile))
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    """Benchmark a local model's variants on this machine's ComfyUI (M3.6)."""
    import asyncio

    from framestudio.app import create_app
    from framestudio.config import Config
    from framestudio.engines.comfyui import bench

    _apply_env(args)
    app = create_app(Config())
    services = app.state.services
    out_dir = Path(args.out_dir or services.paths.root / "bench")
    variants = args.variants.split(",") if args.variants else None

    async def run() -> dict[str, object]:
        try:
            return await bench.bench_model(
                services, args.model, variants, args.reference, args.runs, out_dir
            )
        finally:
            await services.engines["comfyui"].stop()

    entry = asyncio.run(run())
    key, machine = bench.machine_entry(services)
    results = Path(args.results) if args.results else bench.RESULTS
    bench.save(key, machine, args.model, entry, results)
    print(f"Saved under {key} in {results}; pictures and clips in {out_dir}")
    return 0


def cmd_smoke(args: argparse.Namespace) -> int:
    """Run the smoke matrix and write this machine's hardware report (M3.7)."""
    import asyncio

    from framestudio.app import create_app
    from framestudio.config import Config
    from framestudio.engines import smoke
    from framestudio.local_models import reports

    _apply_env(args)
    app = create_app(Config())
    services = app.state.services
    only = args.models.split(",") if args.models else None
    variants = args.variants.split(",") if args.variants else None
    plan = smoke.matrix(services, only, variants, args.engine)
    profile = services.hardware.profile()
    print(f"{reports.report_id(profile)} ({profile.tier}):")
    for item in plan:
        where = f" on {smoke.ENGINE_NAMES[item.engine]}" if item.engine else ""
        print(f"  {item.local_model} / {item.variant}{where}: {item.skip or 'runs'}")
    if args.dry_run or not plan:
        return 0
    if reports.REPORTS.is_dir():
        default_out = reports.REPORTS
    else:
        default_out = services.paths.root / "hw-reports"
    folder = Path(args.out or default_out)
    out_dir = Path(services.paths.root / "smoke")

    async def run() -> reports.HwReport:
        try:
            return await smoke.smoke(services, plan, args.runs, out_dir, args.source)
        finally:
            for engine in services.engines.values():
                await engine.stop()

    report = asyncio.run(run())
    path = folder / f"{report.id}.json"
    old = reports.load(path) if path.exists() else None
    saved = reports.write(reports.merge(old, report), folder)
    print(f"Saved {saved}; pictures and clips in {out_dir}")
    return 0


def cmd_director_evals(args: argparse.Namespace) -> int:
    """Run the Director evals against one model and record its scores (M6.6)."""
    import asyncio
    import os

    from framestudio.director import evals

    os.environ.setdefault("FRAMESTUDIO_SECRETS", "file")  # throw-away data folders only
    tasks = evals.load_tasks()
    if args.tasks:
        wanted = set(args.tasks.split(","))
        tasks = [t for t in tasks if t.id in wanted]
    if args.list:
        for task in tasks:
            print(f"{task.id:32} {task.title}  ({task.source})")
        return 0
    if args.table:
        print(evals.table(evals.load_results(Path(args.out) if args.out else evals.RESULTS)))
        return 0
    source = None
    if args.model.startswith("local/"):
        # A model on this computer (M6.7): served by llama.cpp from the data
        # folder that has it installed; the throw-away task apps borrow it.
        if not args.data_dir:
            print("Give --data-dir: the data folder where llama.cpp and the model are installed.")
            return 2
        from framestudio.app import create_app
        from framestudio.config import Config
        from framestudio.llm.local_api import LocalLLM
        from framestudio.llm.local_check import _Unchecked

        config = Config(
            data_dir=Path(args.data_dir).expanduser().resolve(), secrets="memory", skip_setup=True
        )
        source = create_app(config).state.services
        local = _Unchecked(LocalLLM(source, source.engines["llamacpp"]))  # type: ignore[arg-type]
        model, key, factory = args.model, None, lambda: local
    elif args.model == "offline":
        from framestudio.llm.fake import FakeLLM, demo

        model, key, factory = "fake/fake-large", None, lambda: FakeLLM(default=demo)
    else:
        model, factory = args.model, None
        provider = model.partition("/")[0]
        key = os.environ.get(f"FRAMESTUDIO_LIVE_{provider.upper()}_KEY")
        if args.toolcalls or not key or "/" not in model:
            print(
                f"Give --model provider/model and set FRAMESTUDIO_LIVE_{provider.upper()}_KEY "
                "(or use --model offline, or local/<model> with --data-dir). The tool-call "
                "check runs on local and offline models."
            )
            return 2

    async def stop() -> None:
        if source is not None:
            await source.engines["llamacpp"].stop()

    if args.toolcalls:
        from framestudio.director import toolcalls

        print(f"Tool-call check: {len(toolcalls.CASES)} turns on {model}")

        def tick(done: int, total: int) -> None:
            print(f"  {done}/{total}", end="\r", flush=True)

        async def check_run() -> toolcalls.ToolCheck:
            try:
                assert factory is not None
                return await toolcalls.run_check(factory(), model.partition("/")[2], progress=tick)  # type: ignore[arg-type]
            finally:
                await stop()

        check = asyncio.run(check_run()).model_copy(update={"model": model})
        for turn in check.turns:
            if not (turn.valid and turn.right):
                print(f"  {'invalid' if not turn.valid else 'wrong tool'}: {turn.prompt[:60]} "
                      f"-> {turn.called or 'no call'} {turn.problem or ''}"[:200])  # fmt: skip
        verdict = "passes" if check.passed else "does not pass"
        print(
            f"{model}: {check.valid:.0%} valid calls, {check.right:.0%} right tool, "
            f"{check.seconds:.0f} s; {verdict} (needs {toolcalls.PASS:.0%})"
        )
        if source is not None:
            print(f"Saved {toolcalls.save(check, source.paths.root / 'director-checks')}")
        if args.bundle:
            print(f"Saved {toolcalls.save(check, toolcalls.BUNDLED)}")
        return 0 if check.passed else 1

    print(f"{len(tasks)} tasks on {model}, budget ${args.budget:.2f} (language model only)")

    def show(result: evals.TaskResult) -> None:
        failed = [c.name for c in result.checks if not c.passed]
        mark = "pass" if result.passed else "FAIL"
        print(f"  {mark} {result.id:32} {result.score:4.0%} ${result.cost_usd:.3f} {failed}")

    async def eval_run() -> evals.EvalRun:
        try:
            return await evals.run_evals(
                model, tasks, api_key=key, llm_factory=factory, budget_usd=args.budget,
                progress=show,
            )  # fmt: skip
        finally:
            await stop()

    run = asyncio.run(eval_run())
    if args.model == "offline":
        run.model = "offline/scripted"
    path = evals.write_results(run, Path(args.out) if args.out else evals.RESULTS)
    print(evals.table([run]))
    if run.skipped:
        print(f"Not run (budget): {', '.join(run.skipped)}")
    print(f"Saved {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("alembic").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="framestudio", description="FrameStudio backend")
    parser.add_argument("--version", action="version", version=f"framestudio {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the backend and serve the UI")
    serve.add_argument("--host", help="bind address (default 127.0.0.1, or all with remote access)")
    serve.add_argument("--port", type=int, help="port (default 8790)")
    serve.add_argument("--data-dir", help="data directory (default: per-user data dir)")
    serve.add_argument("--reload", action="store_true", help="restart on code changes")
    serve.add_argument("--dev", action="store_true", help="development mode")
    serve.add_argument(
        "--exit-on-stdin-eof",
        action="store_true",
        help="stop when stdin closes (used by the desktop shell)",
    )
    serve.add_argument("--log-level", default="info")
    serve.set_defaults(func=cmd_serve)

    token = sub.add_parser("token", help="print the access token")
    token.add_argument("--url", action="store_true", help="print a browser sign-in link")
    token.add_argument("--rotate", action="store_true", help="replace the token")
    token.add_argument("--data-dir")
    token.add_argument("--port", type=int)
    token.set_defaults(func=cmd_token)

    openapi = sub.add_parser("openapi", help="write the OpenAPI schema")
    openapi.add_argument("--out", help="output file (default stdout)")
    openapi.set_defaults(func=cmd_openapi)

    check = sub.add_parser("catalog", help="check the model catalog and list it")
    check.add_argument("--dir", help="catalog directory (default: the built-in one)")
    check.set_defaults(func=cmd_catalog)

    previews = sub.add_parser(
        "previews", help="make the cinema pickers' preview artwork (paid; try --dry-run)"
    )
    previews.add_argument("--families", help="comma-separated families (default: all)")
    previews.add_argument("--dry-run", action="store_true", help="price it, make nothing")
    previews.add_argument("--budget", type=float, default=0.0, help="most to spend, in US dollars")
    previews.add_argument("--candidates", type=int, help="pictures per choice to pick from")
    previews.add_argument("--pick", nargs=2, metavar=("FAMILY/ID", "N"), help="install candidate N")
    previews.add_argument("--out", help="artwork folder (default: the one shipped with the app)")
    previews.add_argument("--url", help="backend URL (default: http://127.0.0.1:<port>)")
    previews.add_argument("--data-dir")
    previews.add_argument("--port", type=int)
    previews.set_defaults(func=cmd_previews)

    hardware = sub.add_parser("hardware", help="show this machine's profile and tier (M3.1)")
    hardware.add_argument("--json", action="store_true", help="the full profile as JSON")
    hardware.add_argument("--data-dir")
    hardware.set_defaults(func=cmd_hardware)

    bench_cmd = sub.add_parser(
        "bench", help="time a local model's variants on this machine's ComfyUI (M3.6)"
    )
    bench_cmd.add_argument("model", help="catalog id, e.g. z-image-turbo")
    bench_cmd.add_argument("--variants", help="comma-separated (default: all, downloaded)")
    bench_cmd.add_argument("--reference", help="variant the others are compared with")
    bench_cmd.add_argument("--runs", type=int, default=3, help="runs per variant (first is cold)")
    bench_cmd.add_argument("--out-dir", help="where outputs go (default <data>/bench)")
    bench_cmd.add_argument("--results", help="results file (default: local_models/benchmarks.yaml)")
    bench_cmd.add_argument("--data-dir")
    bench_cmd.set_defaults(func=cmd_bench)

    smoke_cmd = sub.add_parser(
        "smoke",
        help="run every variant curated for this machine's tier and write its hardware "
        "report (M3.7, M3.8)",
    )
    smoke_cmd.add_argument("--models", help="comma-separated model ids (default: all)")
    smoke_cmd.add_argument(
        "--variants", help="exactly these, comma-separated model/variant (curated or not)"
    )
    smoke_cmd.add_argument("--runs", type=int, default=2, help="runs at the default size")
    smoke_cmd.add_argument(
        "--engine",
        choices=["comfyui", "sdcpp"],
        help="run every variant on this engine (default: the one this machine uses for each)",
    )
    smoke_cmd.add_argument(
        "--source", choices=["test-machine", "rented", "community"], default="community"
    )
    smoke_cmd.add_argument(
        "--out", help="report folder (default: hw-reports in a checkout, else <data>/hw-reports)"
    )
    smoke_cmd.add_argument("--dry-run", action="store_true", help="list what would run")
    smoke_cmd.add_argument("--data-dir")
    smoke_cmd.set_defaults(func=cmd_smoke)

    evals_cmd = sub.add_parser(
        "director-evals", help="score the Director on its eval tasks with one model (M6.6)"
    )
    evals_cmd.add_argument(
        "--model",
        default="offline",
        help='"provider/model" (key in FRAMESTUDIO_LIVE_<PROVIDER>_KEY), "local/<model>" '
        '(with --data-dir) or "offline"',
    )
    evals_cmd.add_argument("--tasks", help="comma-separated task ids (default: all)")
    evals_cmd.add_argument(
        "--budget", type=float, default=2.0, help="US$ for the language model, all tasks"
    )
    evals_cmd.add_argument("--out", help="results folder (default: the bundled eval_results)")
    evals_cmd.add_argument("--list", action="store_true", help="list the tasks")
    evals_cmd.add_argument("--table", action="store_true", help="print the recorded results")
    evals_cmd.add_argument(
        "--toolcalls",
        action="store_true",
        help="run the 50-turn tool-call check instead (M6.7: local and offline models)",
    )
    evals_cmd.add_argument(
        "--bundle", action="store_true", help="also save the check with the app (for releases)"
    )
    evals_cmd.add_argument(
        "--data-dir", help="for local/<model>: the data folder with llama.cpp and the model"
    )
    evals_cmd.set_defaults(func=cmd_director_evals)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
