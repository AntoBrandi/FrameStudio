"""Installing llama.cpp (plan step M6.7): the pinned prebuilt archive for this
machine (``plan.install_plan``) from the project's GitHub release, through the
outbound policy (provider ``github``), its SHA-256 checked against the pin
before anything is unpacked. Linux and macOS builds are tar archives whose
shared libraries are versioned symlinks (``libggml.so.1 -> libggml.so.1.0.0``),
so links are kept, but only relative ones that stay inside ``bin/``; Windows
builds are zips (``engines.sdcpp.install.safe_unzip``). ``install.json`` is
written last: nothing counts as installed before then.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import tarfile
import time
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from framestudio.engines.llamacpp.plan import COMMIT, RELEASE, EnginePaths, InstallPlan
from framestudio.engines.sdcpp.install import safe_unzip
from framestudio.jobs.base import JobError

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

CHUNK = 1 << 20


def _refuse(name: str) -> JobError:
    return JobError("unsafe_archive", f"Refused a path in the archive: {name}")


def safe_untar(data: bytes, dest: Path) -> int:
    """Unpack a release tar archive into ``dest`` (replacing it), flattening a
    single top folder; refuses absolute paths, ``..``, devices, hard links and
    symlinks that leave ``dest``. Returns the bytes written."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    root = dest.resolve()
    written = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        members = [m for m in archive.getmembers() if not m.isdir()]
        tops = {PurePosixPath(m.name).parts[0] for m in members}
        strip = len(tops) == 1 and all(len(PurePosixPath(m.name).parts) > 1 for m in members)
        links: list[tuple[Path, str]] = []
        for member in members:
            original = PurePosixPath(member.name)
            if original.is_absolute() or ".." in original.parts:
                raise _refuse(member.name)
            parts = original.parts[1:] if strip else original.parts
            if not parts:
                raise _refuse(member.name)
            target = dest / Path(*parts)
            if root not in target.resolve().parents:
                raise _refuse(member.name)
            if member.issym():
                link = PurePosixPath(member.linkname)
                if link.is_absolute() or ".." in link.parts or len(link.parts) != 1:
                    raise _refuse(f"{member.name} -> {member.linkname}")
                links.append((target, member.linkname))
                continue
            if not member.isfile():  # hard links, devices, fifos
                raise _refuse(member.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            assert source is not None
            with source, target.open("wb") as out:
                shutil.copyfileobj(source, out, CHUNK)
            written += member.size
            if member.mode & 0o111 or ".so" in target.name or target.suffix == ".dylib":
                target.chmod(0o755)
        for target, name in links:  # siblings in the same folder only
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(name, target)
        for target, name in links:  # chains (a.so -> a.so.1 -> a.so.1.0.0) end in a file here
            resolved = target.resolve()
            if not resolved.is_file() or root not in resolved.parents:
                shutil.rmtree(dest)
                raise _refuse(f"{target.name} -> {name}")
    return written


async def install_llamacpp(
    services: Services, plan: InstallPlan, paths: EnginePaths, ctx: JobContext
) -> dict[str, Any]:
    """Download, check and unpack ``plan``'s build into ``paths``; returns the manifest."""
    build = plan.build
    if build is None:
        raise JobError("no_build", plan.note or "No llama.cpp build for this machine.")
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.manifest.unlink(missing_ok=True)  # not installed until the end
    ctx.progress(0.02, "Downloading llama.cpp")
    digest = hashlib.sha256()
    buffer = io.BytesIO()
    async with (
        services.outbound.client("github", timeout=300, follow_redirects=True) as client,
        client.stream("GET", build.url) as response,
    ):
        if response.status_code != 200:
            raise JobError(
                "download_failed", f"GitHub answered {response.status_code} for {build.asset}."
            )
        async for chunk in response.aiter_bytes(CHUNK):
            digest.update(chunk)
            buffer.write(chunk)
            ctx.progress(0.02 + 0.8 * min(1.0, buffer.tell() / build.bytes), "Downloading")
    if buffer.tell() != build.bytes or digest.hexdigest() != build.sha256:
        raise JobError(
            "checksum", f"{build.asset} did not match its pinned checksum; nothing was installed."
        )
    ctx.progress(0.85, "Unpacking")
    data = buffer.getvalue()
    if build.asset.endswith(".zip"):
        written = safe_unzip(data, paths.bin)
    else:
        written = safe_untar(data, paths.bin)
    server = paths.server(windows=build.os == "windows")
    if not server.is_file():
        raise JobError("incomplete", f"{build.asset} holds no llama-server program.")
    manifest = {
        "engine": "llamacpp",
        "release": RELEASE,
        "commit": COMMIT,
        "backend": build.backend,
        "placement": plan.placement,
        "asset": build.asset,
        "sha256": build.sha256,
        "installed_at": time.time(),
        "bytes": written,
    }
    paths.manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    ctx.progress(1.0, "Installed")
    return manifest
