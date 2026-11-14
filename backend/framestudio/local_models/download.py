"""Segmented, resumable, verified downloads (plan step M3.4).

Adapted from VoiceStudio's ``services/segmented_download.py`` (AGPL-3.0): a
file is fetched as byte ranges over several connections at once; finished
ranges are recorded next to the ``.part`` file, so a paused, failed or
interrupted download continues where it stopped; the result must have the
expected size and SHA-256 before it replaces anything.

FrameStudio's differences: requests go through the outbound policy's client
(``services.outbound.client("huggingface")``), whose transport checks every
hop, redirects included, against Hugging Face's hosts; redirects are followed
by hand so the token reaches ``huggingface.co`` itself and never a storage
host (those URLs are pre-signed); each range is retried on transient errors
with a pause; the checksum runs in a thread; and failures come back as
:class:`DownloadError` with a code and a sentence for people.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import json
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx2

from framestudio.net import OutboundBlocked

CONNECTIONS = 8
MIN_SEGMENT = 4 * 1024 * 1024
MAX_SEGMENT = 16 * 1024 * 1024
READ_CHUNK = 1024 * 1024
ATTEMPTS = 4
#: Hosts that may see the Hugging Face token (never its storage hosts).
TOKEN_HOSTS = frozenset({"huggingface.co", "hf.co"})


class DownloadError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Target:
    url: str
    size: int
    ranges: bool


def resolve_url(repo: str, revision: str, path: str) -> str:
    return f"https://huggingface.co/{repo}/resolve/{revision}/{path}"


def _auth(url: str, token: str | None) -> dict[str, str]:
    host = httpx2.URL(url).host
    return {"Authorization": f"Bearer {token}"} if token and host in TOKEN_HOSTS else {}


def _http_error(response: httpx2.Response, url: str) -> DownloadError:
    status = response.status_code
    if status in (401, 403):
        return DownloadError(
            "auth",
            "Hugging Face refused this download: the model may be gated. Accept its terms on "
            "huggingface.co and add a token in Settings › Connections.",
        )
    if status == 404:
        return DownloadError("not_found", f"Hugging Face has no such file: {httpx2.URL(url).path}")
    return DownloadError("http", f"Hugging Face answered HTTP {status}.")


def _transient(status: int) -> bool:
    return status == 429 or status >= 500


async def _retrying(make: Callable[[], Awaitable[None]], what: str) -> None:
    """Run ``make`` again after transient failures (dropped connections,
    timeouts, busy servers), waiting 1, 2, 4 seconds; other errors pass."""
    delay = 1.0
    for attempt in range(1, ATTEMPTS + 1):
        try:
            await make()
            return
        except OutboundBlocked as exc:
            raise DownloadError("blocked", str(exc)) from None
        except DownloadError as exc:
            if exc.code != "transient" or attempt == ATTEMPTS:
                if exc.code == "transient":
                    raise DownloadError(
                        "network", f"The download kept failing ({what}); try again later."
                    ) from None
                raise
        except (httpx2.TransportError, httpx2.StreamError):
            if attempt == ATTEMPTS:
                raise DownloadError(
                    "network", "The connection kept dropping; check the network and resume."
                ) from None
        await asyncio.sleep(delay)
        delay *= 2


async def probe(client: httpx2.AsyncClient, url: str, token: str | None) -> Target:
    """Follow redirects by hand (the token stays on Hugging Face's own hosts)
    to the storage URL; its size and whether it serves byte ranges."""
    current = url
    for _ in range(10):
        response = await client.head(current, headers=_auth(current, token))
        if response.status_code in (301, 302, 303, 307, 308) and "location" in response.headers:
            current = str(httpx2.URL(current).join(response.headers["location"]))
            continue
        if _transient(response.status_code):
            raise DownloadError("transient", f"HTTP {response.status_code}")
        if not response.is_success:
            raise _http_error(response, url)
        length = response.headers.get("content-length", "")
        accepts = response.headers.get("accept-ranges", "").lower() == "bytes"
        return Target(current, int(length) if length.isdigit() else 0, accepts)
    raise DownloadError("http", "Too many redirects.")


def plan(size: int, connections: int = CONNECTIONS) -> list[tuple[int, int]]:
    """Contiguous inclusive ranges, small enough to resume cheaply."""
    count = max(1, min(connections, size // MIN_SEGMENT or 1))
    step = max(MIN_SEGMENT, min(-(-size // count), MAX_SEGMENT))
    ranges, start = [], 0
    while start < size:
        end = min(start + step, size) - 1
        ranges.append((start, end))
        start = end + 1
    return ranges


def _manifest(part: Path) -> Path:
    return part.with_name(part.name + ".done")


def load_done(part: Path, size: int) -> set[tuple[int, int]]:
    """Ranges already written, trusted only if the partial file still has
    its full (preallocated) size and the record matches it."""
    try:
        if part.stat().st_size != size:
            return set()
        data = json.loads(_manifest(part).read_text())
        if not isinstance(data, dict) or data.get("size") != size:
            return set()
        done = set()
        for item in data.get("done", []):
            if (
                not isinstance(item, list)
                or len(item) != 2
                or not all(type(v) is int for v in item)
                or not 0 <= item[0] <= item[1] < size
            ):
                return set()
            done.add((item[0], item[1]))
        return done
    except (OSError, ValueError):
        return set()


def save_done(part: Path, size: int, done: set[tuple[int, int]]) -> None:
    tmp = _manifest(part).with_suffix(".tmp")
    tmp.write_text(json.dumps({"size": size, "done": sorted(list(r) for r in done)}))
    os.replace(tmp, _manifest(part))


def _preallocate(part: Path, size: int) -> None:
    """Make the partial file ``size`` bytes; a resized one forgets its record."""
    try:
        handle = part.open("r+b")
    except FileNotFoundError:
        _manifest(part).unlink(missing_ok=True)
        handle = part.open("a+b")
    with handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() != size:
            _manifest(part).unlink(missing_ok=True)
            handle.truncate(size)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.IGNORECASE)


async def download(
    client: httpx2.AsyncClient,
    url: str,
    dest: Path,
    *,
    size: int,
    sha256: str,
    token: str | None = None,
    on_bytes: Callable[[int], None] | None = None,
    connections: int | None = None,
) -> None:
    """Download ``url`` to ``dest`` (through ``dest.part``), resuming what an
    earlier attempt left, and verify size and SHA-256 before moving it into
    place. Cancelling (pause) leaves the partial file for the next attempt."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    target: Target | None = None

    async def find() -> None:
        nonlocal target
        target = await probe(client, url, token)

    await _retrying(find, "finding the file")
    assert target is not None
    if target.size and target.size != size:
        raise DownloadError(
            "size", f"Hugging Face reports {target.size} bytes, the catalog {size}; not downloaded."
        )
    try:
        if target.ranges:
            await _ranges(
                client, target.url, part, size, token, on_bytes, connections or CONNECTIONS
            )
        else:
            await _retrying(
                lambda: _single(client, target.url, part, token, on_bytes), "downloading"
            )
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise DownloadError(
                "disk_full", "The disk filled up; free some space and resume the download."
            ) from None
        raise
    if part.stat().st_size != size:
        raise DownloadError("size", "The download came out the wrong size; it will start over.")
    actual = await asyncio.to_thread(sha256_of, part)
    if actual != sha256:
        part.unlink(missing_ok=True)
        _manifest(part).unlink(missing_ok=True)
        raise DownloadError(
            "checksum", "The download was corrupt (its checksum did not match); try again."
        )
    os.replace(part, dest)
    _manifest(part).unlink(missing_ok=True)


async def _ranges(
    client: httpx2.AsyncClient,
    url: str,
    part: Path,
    size: int,
    token: str | None,
    on_bytes: Callable[[int], None] | None,
    connections: int,
) -> None:
    done = load_done(part, size)
    _preallocate(part, size)
    todo = [r for r in plan(size, connections) if r not in done]
    lock = asyncio.Lock()
    gate = asyncio.Semaphore(max(1, connections))

    async def fetch(start: int, end: int) -> None:
        headers = {**_auth(url, token), "Range": f"bytes={start}-{end}"}
        got = 0
        try:
            async with client.stream("GET", url, headers=headers) as response:
                if _transient(response.status_code):
                    raise DownloadError("transient", f"HTTP {response.status_code}")
                if response.status_code != 206:
                    raise _http_error(response, url)
                match = _RANGE.fullmatch(response.headers.get("content-range", "").strip())
                if (
                    match is None
                    or (int(match[1]), int(match[2])) != (start, end)
                    or (match[3] != "*" and int(match[3]) != size)
                ):
                    raise DownloadError(
                        "http", f"The server sent the wrong range for {start}-{end}."
                    )
                with part.open("r+b") as handle:
                    handle.seek(start)
                    async for chunk in response.aiter_bytes(READ_CHUNK):
                        handle.write(chunk)
                        got += len(chunk)
                        if on_bytes:
                            on_bytes(len(chunk))
        except BaseException:
            if on_bytes and got:
                on_bytes(-got)  # this range starts over
            raise
        if got != end - start + 1:
            if on_bytes:
                on_bytes(-got)
            raise DownloadError("transient", f"short read for {start}-{end}")
        async with lock:
            done.add((start, end))
            save_done(part, size, done)

    async def one(start: int, end: int) -> None:
        async with gate:
            await _retrying(lambda: fetch(start, end), f"bytes {start}-{end}")

    tasks = [asyncio.ensure_future(one(s, e)) for s, e in todo]
    try:
        if tasks:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for task in tasks:
        if not task.cancelled() and task.exception() is not None:
            raise task.exception()  # type: ignore[misc]


async def _single(
    client: httpx2.AsyncClient,
    url: str,
    part: Path,
    token: str | None,
    on_bytes: Callable[[int], None] | None,
) -> None:
    got = 0
    try:
        async with client.stream("GET", url, headers=_auth(url, token)) as response:
            if _transient(response.status_code):
                raise DownloadError("transient", f"HTTP {response.status_code}")
            if not response.is_success:
                raise _http_error(response, url)
            with part.open("wb") as handle:
                async for chunk in response.aiter_bytes(READ_CHUNK):
                    handle.write(chunk)
                    got += len(chunk)
                    if on_bytes:
                        on_bytes(len(chunk))
    except BaseException:
        if on_bytes and got:
            on_bytes(-got)
        # A single stream cannot resume; drop what arrived. Synchronous on
        # purpose: this also runs while the task is being cancelled.
        with contextlib.suppress(OSError):
            part.unlink()  # noqa: ASYNC240
        raise
