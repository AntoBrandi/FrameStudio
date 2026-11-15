"""Installing stable-diffusion.cpp (plan step M3.8): the pinned prebuilt
archive for this machine (``plan.install_plan``) from the project's GitHub
release, through the outbound policy (provider ``github``), its SHA-256
checked against the pin before anything is unpacked. The archive is unpacked
into ``bin/`` (no paths outside it, no links), the programs made executable,
and ``install.json`` written last: nothing counts as installed before then.
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import stat
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from framestudio.engines.sdcpp.plan import COMMIT, RELEASE, EnginePaths, InstallPlan
from framestudio.jobs.base import JobError

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

CHUNK = 1 << 20


def safe_unzip(data: bytes, dest: Path) -> int:
    """Unpack a release archive into ``dest`` (replacing it), flattening a
    single top folder if there is one; refuses absolute paths, ``..`` and
    links. Returns the bytes written."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    root = dest.resolve()
    written = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = [m for m in archive.infolist() if not m.is_dir()]
        tops = {PurePosixPath(m.filename).parts[0] for m in members}
        strip = len(tops) == 1 and all(len(PurePosixPath(m.filename).parts) > 1 for m in members)
        for member in members:
            mode = member.external_attr >> 16
            if stat.S_ISLNK(mode):
                continue
            original = PurePosixPath(member.filename.replace("\\", "/"))
            if original.is_absolute() or ".." in original.parts:
                raise JobError("unsafe_archive", f"Refused an archive path: {member.filename}")
            parts = original.parts[1:] if strip else original.parts
            if not parts:
                raise JobError(
                    "unsafe_archive", f"Refused a path in the archive: {member.filename}"
                )
            target = (dest / Path(*parts)).resolve()
            if root not in target.parents:
                raise JobError(
                    "unsafe_archive", f"Refused a path in the archive: {member.filename}"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out, CHUNK)
            written += member.file_size
            if mode & 0o111 or target.suffix in ("", ".so") or ".so." in target.name:
                target.chmod(0o755)
    return written


async def install_sdcpp(
    services: Services, plan: InstallPlan, paths: EnginePaths, ctx: JobContext
) -> dict[str, Any]:
    """Download, check and unpack ``plan``'s build into ``paths``; returns the manifest."""
    build = plan.build
    if build is None:
        raise JobError("no_build", plan.note or "No stable-diffusion.cpp build for this machine.")
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.manifest.unlink(missing_ok=True)  # not installed until the end
    ctx.progress(0.02, "Downloading stable-diffusion.cpp")
    digest = hashlib.sha256()
    buffer = io.BytesIO()
    async with (
        services.outbound.client("github", timeout=300, follow_redirects=True) as client,
        client.stream("GET", build.url) as response,
    ):
        if response.status_code != 200:
            raise JobError(
                "download_failed",
                f"GitHub answered {response.status_code} for {build.asset}.",
            )
        async for chunk in response.aiter_bytes(CHUNK):
            digest.update(chunk)
            buffer.write(chunk)
            ctx.progress(0.02 + 0.8 * min(1.0, buffer.tell() / build.bytes), "Downloading")
    if buffer.tell() != build.bytes or digest.hexdigest() != build.sha256:
        raise JobError(
            "checksum",
            f"{build.asset} did not match its pinned checksum; nothing was installed.",
        )
    ctx.progress(0.85, "Unpacking")
    written = safe_unzip(buffer.getvalue(), paths.bin)
    server = paths.server(windows=build.os == "windows")
    if not server.is_file():
        raise JobError("incomplete", f"{build.asset} holds no sd-server program.")
    manifest = {
        "engine": "sdcpp",
        "release": RELEASE,
        "commit": COMMIT,
        "backend": build.backend,
        "asset": build.asset,
        "sha256": build.sha256,
        "installed_at": time.time(),
        "bytes": written,
    }
    paths.manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    ctx.progress(1.0, "Installed")
    return manifest
