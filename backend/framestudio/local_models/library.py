"""The local model library (plan step M3.4): install, pause, resume, verify
and remove model variants.

An install is one variant; its files go to ``<data>/models/<folder>/<name>``
in ComfyUI's layout. Files are shared between variants (a text encoder, a
VAE): a complete, checked file is recorded once in ``model_files`` and
downloaded once; removing a variant deletes only files no other variant still
uses. A download is a job on the ``download`` lane, one at a time; pausing
cancels the job and leaves the partial files, resuming queues it again and
continues from the finished byte ranges; a restart turns a running download
into a paused one. Licenses that limit use must be accepted first, and the
disk must have room for what is left plus some headroom.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from framestudio.db.base import utcnow
from framestudio.db.models import Job, LicenseAcceptance, ModelFileRow, ModelInstall
from framestudio.jobs.base import JobContext, JobError, JobKind, JobSnapshot
from framestudio.local_models import LocalCatalog, Variant
from framestudio.local_models.download import (
    DownloadError,
    _manifest,
    download,
    load_done,
    resolve_url,
    sha256_of,
)
from framestudio.local_models.fit import engine_here, rated_profile
from framestudio.local_models.recommend import ModelChoice, all_models

if TYPE_CHECKING:
    from framestudio.services import Services

log = logging.getLogger("framestudio")

InstallStatus = Literal["queued", "downloading", "paused", "verifying", "installed", "failed"]
#: Free disk to keep beyond a download.
HEADROOM_BYTES = 2 * 1024**3
#: How often progress reaches the database (events go out more often).
PERSIST_EVERY = 2.0
EVENT_EVERY = 0.25
_ALWAYS = ConfigDict(json_schema_serialization_defaults_required=True)


class InstallOut(BaseModel):
    model_config = _ALWAYS

    id: str
    model_id: str
    variant_id: str
    status: InstallStatus
    bytes_total: int
    bytes_done: int
    error_code: str | None
    error_message: str | None
    job_id: str | None
    installed_at: datetime | None
    verified_at: datetime | None


class LibraryModel(ModelChoice):
    #: Installs of this model's variants (by variant id).
    installs: dict[str, InstallOut]
    #: The license is accepted, or needs no acceptance.
    license_accepted: bool


class LibraryError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def local_names(catalog: LocalCatalog) -> dict[str, str]:
    """Each file's path under the models folder: ``<folder>/<file name>``,
    or ``<folder>/<id><suffix>`` when two files would share a name."""
    seen: dict[str, list[str]] = {}
    for file_id, entry in catalog.files.items():
        name = f"{entry.folder}/{PurePosixPath(entry.path).name}"
        seen.setdefault(name, []).append(file_id)
    names = {}
    for name, ids in seen.items():
        for file_id in ids:
            if len(ids) == 1:
                names[file_id] = name
            else:
                entry = catalog.files[file_id]
                names[file_id] = f"{entry.folder}/{file_id}{PurePosixPath(entry.path).suffix}"
    return names


def _out(row: ModelInstall) -> InstallOut:
    return InstallOut(
        id=row.id,
        model_id=row.model_id,
        variant_id=row.variant_id,
        status=row.status,  # type: ignore[arg-type]
        bytes_total=row.bytes_total,
        bytes_done=row.bytes_done,
        error_code=row.error_code,
        error_message=row.error_message,
        job_id=row.job_id,
        installed_at=row.installed_at,
        verified_at=row.verified_at,
    )


class ModelLibrary:
    def __init__(self, services: Services, catalog: LocalCatalog) -> None:
        self._services = services
        self.catalog = catalog
        self.root = services.paths.models
        self.names = local_names(catalog)
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ reading

    def path(self, file_id: str) -> Path:
        return self.root / self.names[file_id]

    def _variant(self, model_id: str, variant_id: str) -> Variant:
        model = self.catalog.models.get(model_id)
        if model is None or variant_id not in model.variants:
            raise LibraryError(404, f"No local model {model_id}/{variant_id}.")
        return model.variants[variant_id]

    def engine_for(self, variant: Variant) -> str | None:
        """The engine this machine runs ``variant`` with (M3.8)."""
        profile = rated_profile(self._services.hardware.profile(), self.catalog)
        return engine_here(variant, profile)

    def files_here(self, variant: Variant) -> list[str]:
        """The files this machine needs for ``variant``: those of its engine."""
        return variant.files_for(self.engine_for(variant))

    def ready_for(self, model_id: str, variant_id: str, engine: str, present: set[str]) -> bool:
        """``engine`` has every file it needs for the variant on disk."""
        variant = self._variant(model_id, variant_id)
        return all(f in present for f in variant.files_for(engine))

    def installs(self) -> list[InstallOut]:
        with self._services.db.session() as session:
            rows = session.scalars(select(ModelInstall).order_by(ModelInstall.created_at)).all()
            return [_out(r) for r in rows]

    def install(self, install_id: str) -> InstallOut:
        with self._services.db.session() as session:
            row = session.get(ModelInstall, install_id)
            if row is None:
                raise LibraryError(404, "No such install.")
            return _out(row)

    def accepted_licenses(self) -> set[str]:
        with self._services.db.session() as session:
            return set(session.scalars(select(LicenseAcceptance.license_id)).all())

    def models(self) -> list[LibraryModel]:
        """Every local model with its variants rated for this machine, its
        installs and whether its license is accepted."""
        profile = self._services.hardware.profile()
        installs = self.installs()
        accepted = self.accepted_licenses()
        out = []
        for choice in all_models(self.catalog, profile, self._services.timings):
            mine = {i.variant_id: i for i in installs if i.model_id == choice.model_id}
            out.append(
                LibraryModel(
                    **choice.model_dump(),
                    installs=mine,
                    license_accepted=not choice.license.accept or choice.license_id in accepted,
                )
            )
        return out

    def present(self) -> set[str]:
        """Files on disk, complete and checked."""
        with self._services.db.session() as session:
            rows = session.scalars(select(ModelFileRow)).all()
            return {r.file_id for r in rows if self.path(r.file_id).is_file()}

    def _done_bytes(self, files: list[str], present: set[str]) -> int:
        done = 0
        for file_id in files:
            entry = self.catalog.files[file_id]
            if file_id in present:
                done += entry.bytes
                continue
            dest = self.path(file_id)
            part = dest.with_name(dest.name + ".part")
            done += sum(end - start + 1 for start, end in load_done(part, entry.bytes))
        return done

    # ------------------------------------------------------------ actions

    def _publish(self, out: InstallOut) -> None:
        self._services.events.publish("model_install.updated", out.model_dump(mode="json"))

    def _check_room(self, missing_bytes: int) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self.root).free
        if missing_bytes + HEADROOM_BYTES > free:
            need = (missing_bytes + HEADROOM_BYTES) / 1e9
            raise LibraryError(
                507,
                f"Not enough disk space: this needs {need:.1f} GB free and "
                f"{free / 1e9:.1f} GB is. Free some space, or choose a smaller variant.",
            )

    async def start(self, model_id: str, variant_id: str, accept_license: bool) -> InstallOut:
        """Install a variant: check the license and the disk, then queue its download."""
        variant = self._variant(model_id, variant_id)
        model = self.catalog.models[model_id]
        license_ = self.catalog.licenses[model.license]
        async with self._lock:
            existing = await asyncio.to_thread(self._find, model_id, variant_id)
            busy = ("queued", "downloading", "verifying", "installed")
            if existing is not None and existing.status in busy:
                return existing
            if license_.accept:
                if accept_license:
                    await asyncio.to_thread(self._accept, model.license)
                elif model.license not in await asyncio.to_thread(self.accepted_licenses):
                    raise LibraryError(
                        409,
                        f"Accept the {license_.name} first "
                        f"({license_.url or 'see the model card'}).",
                    )
            present = await asyncio.to_thread(self.present)
            files = self.files_here(variant)
            total = sum(self.catalog.files[f].bytes for f in files)
            done = await asyncio.to_thread(self._done_bytes, files, present)
            await asyncio.to_thread(self._check_room, total - done)
            try:
                await asyncio.to_thread(self._services.connections.allow_download, "huggingface")
            except Exception as exc:  # switched off by the user
                raise LibraryError(409, str(exc)) from None
            if existing is not None:
                return await self._queue_again(existing.id)
            return await self._queue_new(model_id, variant_id, total, done)

    def _find(self, model_id: str, variant_id: str) -> InstallOut | None:
        with self._services.db.session() as session:
            row = session.scalars(
                select(ModelInstall).where(
                    ModelInstall.model_id == model_id, ModelInstall.variant_id == variant_id
                )
            ).first()
            return _out(row) if row else None

    def _accept(self, license_id: str) -> None:
        with self._services.db.session() as session:
            if session.get(LicenseAcceptance, license_id) is None:
                session.add(LicenseAcceptance(license_id=license_id))

    async def _queue_new(self, model_id: str, variant_id: str, total: int, done: int) -> InstallOut:
        name = self.catalog.models[model_id].name
        label = self.catalog.models[model_id].variants[variant_id].label
        install_id = ""

        def add(session: Any, job: Job) -> None:
            nonlocal install_id
            row = ModelInstall(
                model_id=model_id,
                variant_id=variant_id,
                status="queued",
                bytes_total=total,
                bytes_done=done,
                job_id=job.id,
            )
            session.add(row)
            session.flush()
            install_id = row.id
            job.payload = {"install_id": row.id, "title": job.title}

        title = f"Download {name} · {label}"
        await self._services.jobs.submit(
            DownloadJob.kind, {"title": title}, title=title, before_commit=add
        )
        out = await asyncio.to_thread(self.install, install_id)
        self._publish(out)
        return out

    async def _queue_again(self, install_id: str) -> InstallOut:
        current = await asyncio.to_thread(self.install, install_id)
        if current.job_id:
            job = await self._services.jobs.get(current.job_id)
            if job.kind != DownloadJob.kind:
                pass  # after a failed check: a new download job, below
            elif job.state in ("failed", "cancelled", "interrupted"):
                await self._services.jobs.retry(current.job_id)
                return await asyncio.to_thread(self.install, install_id)
            if job.state in ("queued", "running"):
                return current
        model = self.catalog.models[current.model_id]
        title = f"Download {model.name} · {model.variants[current.variant_id].label}"

        def link(session: Any, job: Job) -> None:
            row = session.get(ModelInstall, install_id)
            row.job_id, row.status, row.error_code, row.error_message = job.id, "queued", None, None
            job.payload = {"install_id": install_id, "title": title}

        await self._services.jobs.submit(
            DownloadJob.kind, {"title": title}, title=title, before_commit=link
        )
        out = await asyncio.to_thread(self.install, install_id)
        self._publish(out)
        return out

    async def pause(self, install_id: str) -> InstallOut:
        current = await asyncio.to_thread(self.install, install_id)
        if current.status not in ("queued", "downloading") or not current.job_id:
            raise LibraryError(409, "Only a download in progress can be paused.")
        await self._services.jobs.cancel(current.job_id)
        return await asyncio.to_thread(self.install, install_id)

    async def resume(self, install_id: str) -> InstallOut:
        current = await asyncio.to_thread(self.install, install_id)
        if current.status not in ("paused", "failed"):
            raise LibraryError(409, "Only a paused or failed download can be resumed.")
        return await self.start(current.model_id, current.variant_id, accept_license=False)

    async def verify(self, install_id: str) -> InstallOut:
        current = await asyncio.to_thread(self.install, install_id)
        if current.status != "installed":
            raise LibraryError(409, "Only an installed model can be verified.")
        title = f"Verify {self.catalog.models[current.model_id].name}"

        def mark(session: Any, job: Job) -> None:
            row = session.get(ModelInstall, install_id)
            row.status, row.job_id = "verifying", job.id
            job.payload = {"install_id": install_id, "title": title}

        await self._services.jobs.submit(
            VerifyJob.kind, {"title": title}, title=title, before_commit=mark
        )
        out = await asyncio.to_thread(self.install, install_id)
        self._publish(out)
        return out

    async def remove(self, install_id: str) -> None:
        """Remove a variant: stop its download, then delete the files (and
        partial files) no other variant uses."""
        current = await asyncio.to_thread(self.install, install_id)
        if current.status in ("queued", "downloading", "verifying") and current.job_id:
            await self._services.jobs.cancel(current.job_id)
        await asyncio.to_thread(self._remove, install_id)
        self._services.events.publish("model_install.removed", {"id": install_id})

    def _remove(self, install_id: str) -> None:
        with self._services.db.session() as session:
            row = session.get(ModelInstall, install_id)
            if row is None:
                return
            mine = self._variant(row.model_id, row.variant_id).all_files
            others = {
                f
                for other in session.scalars(
                    select(ModelInstall).where(ModelInstall.id != install_id)
                )
                for f in self._variant(other.model_id, other.variant_id).all_files
            }
            session.delete(row)
            for file_id in mine - others:
                dest = self.path(file_id)
                part = dest.with_name(dest.name + ".part")
                for path in (dest, part, _manifest(part)):
                    path.unlink(missing_ok=True)
                file_row = session.get(ModelFileRow, file_id)
                if file_row is not None:
                    session.delete(file_row)

    # ------------------------------------------------------------ jobs

    def on_job_change(self, job: JobSnapshot) -> None:
        """Keep an install's status in step with its job (worker thread)."""
        status: dict[str, InstallStatus] = {
            "queued": "queued",
            "running": "downloading",
            "succeeded": "installed",
            "cancelled": "paused",
            "interrupted": "paused",
            "failed": "failed",
        }
        install_id = (job.payload or {}).get("install_id")
        if not install_id or job.state not in status:
            return
        with self._services.db.session() as session:
            row = session.get(ModelInstall, install_id)
            if row is None or row.job_id != job.id:
                return
            if job.kind == VerifyJob.kind:
                new = {"running": "verifying", "queued": "verifying"}.get(job.state, "installed")
                if job.state == "failed":
                    new = "failed"
            else:
                new = status[job.state]
            row.status = new
            if job.state == "succeeded" and job.kind == DownloadJob.kind:
                row.installed_at = row.verified_at = utcnow()
                row.bytes_done = row.bytes_total
            if job.state == "succeeded" and job.kind == VerifyJob.kind:
                row.verified_at = utcnow()
            if job.state == "failed":
                row.error_code, row.error_message = job.error_code, job.error_message
            elif job.state in ("queued", "running", "succeeded"):
                row.error_code = row.error_message = None
            if job.state in ("cancelled", "interrupted"):
                row.bytes_done = self._done_bytes(
                    self.files_here(self._variant(row.model_id, row.variant_id)), self.present()
                )
            out = _out(row)
        self._publish(out)

    async def run_download(self, ctx: JobContext) -> dict[str, Any]:
        install_id = ctx.payload["install_id"]
        current = await asyncio.to_thread(self.install, install_id)
        variant = self._variant(current.model_id, current.variant_id)
        files = self.files_here(variant)
        present = await asyncio.to_thread(self.present)
        missing = [f for f in files if f not in present]
        total = sum(self.catalog.files[f].bytes for f in files)
        done = await asyncio.to_thread(self._done_bytes, files, present)
        try:
            await asyncio.to_thread(self._check_room, total - done)
        except LibraryError as exc:
            raise JobError("disk_full", exc.message) from None
        token = await asyncio.to_thread(self._services.connections.api_key, "huggingface")
        progress = {"done": done, "event": 0.0, "persist": time.monotonic()}

        def on_bytes(delta: int) -> None:
            progress["done"] += delta
            now = time.monotonic()
            ctx.progress(progress["done"] / total if total else 1.0, "Downloading")
            if now - progress["event"] >= EVENT_EVERY:
                progress["event"] = now
                self._publish(
                    current.model_copy(
                        update={"status": "downloading", "bytes_done": progress["done"]}
                    )
                )
            if now - progress["persist"] >= PERSIST_EVERY:
                progress["persist"] = now
                self._save_progress(install_id, progress["done"])

        async with self._services.outbound.client("huggingface", timeout=60) as client:
            for file_id in missing:
                entry = self.catalog.files[file_id]
                try:
                    await download(
                        client,
                        resolve_url(entry.repo, entry.revision, entry.path),
                        self.path(file_id),
                        size=entry.bytes,
                        sha256=entry.sha256,
                        token=token,
                        on_bytes=on_bytes,
                    )
                except DownloadError as exc:
                    await asyncio.to_thread(self._save_progress, install_id, progress["done"])
                    raise JobError(exc.code, exc.message) from None
                await asyncio.to_thread(self._record_file, file_id)
        return {"install_id": install_id, "files": len(files)}

    def _save_progress(self, install_id: str, done: int) -> None:
        with self._services.db.session() as session:
            row = session.get(ModelInstall, install_id)
            if row is not None:
                row.bytes_done = max(0, done)

    def _record_file(self, file_id: str) -> None:
        entry = self.catalog.files[file_id]
        with self._services.db.session() as session:
            row = session.get(ModelFileRow, file_id)
            if row is None:
                session.add(
                    ModelFileRow(
                        file_id=file_id,
                        rel_path=self.names[file_id],
                        bytes=entry.bytes,
                        sha256=entry.sha256,
                    )
                )

    async def run_verify(self, ctx: JobContext) -> dict[str, Any]:
        install_id = ctx.payload["install_id"]
        current = await asyncio.to_thread(self.install, install_id)
        variant = self._variant(current.model_id, current.variant_id)
        files = self.files_here(variant)
        bad = []
        for index, file_id in enumerate(files):
            entry = self.catalog.files[file_id]
            path = self.path(file_id)
            ok = path.is_file() and path.stat().st_size == entry.bytes
            ok = ok and await asyncio.to_thread(sha256_of, path) == entry.sha256
            if not ok:
                bad.append(file_id)
                await asyncio.to_thread(self._forget_file, file_id)
            ctx.progress((index + 1) / len(files), "Checking files")
        if bad:
            names = ", ".join(PurePosixPath(self.names[f]).name for f in bad)
            raise JobError(
                "changed",
                f"Files changed or missing on disk ({names}); resume to download them again.",
            )
        return {"install_id": install_id, "verified": len(files)}

    def _forget_file(self, file_id: str) -> None:
        with self._services.db.session() as session:
            row = session.get(ModelFileRow, file_id)
            if row is not None:
                session.delete(row)
        self.path(file_id).unlink(missing_ok=True)


class DownloadJob(JobKind):
    kind: ClassVar[str] = "model.download"
    lane = "download"

    def title(self, payload: dict[str, Any]) -> str:
        return str(payload.get("title", "Download a model"))

    async def run(self, ctx: JobContext) -> dict[str, Any] | None:
        return await ctx.services.model_library.run_download(ctx)

    def on_change(self, services: Services, job: JobSnapshot) -> None:
        services.model_library.on_job_change(job)


class VerifyJob(JobKind):
    kind: ClassVar[str] = "model.verify"
    lane = "cpu"

    def title(self, payload: dict[str, Any]) -> str:
        return str(payload.get("title", "Verify a model"))

    async def run(self, ctx: JobContext) -> dict[str, Any] | None:
        return await ctx.services.model_library.run_verify(ctx)

    def on_change(self, services: Services, job: JobSnapshot) -> None:
        services.model_library.on_job_change(job)
