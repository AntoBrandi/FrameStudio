"""A stand-in for Hugging Face downloads (decision D8): the offline demo
(``FRAMESTUDIO_FAKE_PROVIDERS=1``) and the tests download the tiny test models
of ``test_catalog.yaml`` through the real downloader without a network.

Like the Hub, a ``resolve`` URL redirects to a storage host with a pre-signed
URL, which serves byte ranges. Gated repositories want a token (one starting
``fs-test-ok``); a delay per chunk makes downloads slow enough to pause; and
tests can drop connections mid-range or corrupt a file. Every request is
recorded, so tests can check the token never reaches the storage host.
"""

from __future__ import annotations

import asyncio
import random
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import cache
from typing import Any

import httpx2

HUB = "huggingface.co"
STORAGE = "cas-bridge.xethub.hf.co"
ACCEPTED = "fs-test-ok"
CHUNK = 256 * 1024
_RESOLVE = re.compile(r"^/(?P<repo>[^/]+/[^/]+)/resolve/(?P<rev>[0-9a-f]{40})/(?P<path>.+)$")
_RANGE = re.compile(r"bytes=(\d+)-(\d+)$")


@cache
def test_content(file_id: str, size: int) -> bytes:
    """The bytes of a test model file: deterministic, so its SHA-256 is known."""
    return random.Random(f"framestudio-test:{file_id}").randbytes(size)  # noqa: S311 - not crypto


@dataclass
class Recorded:
    method: str
    host: str
    path: str
    authorized: bool
    #: The Range header, if any.
    range: str | None = None


@dataclass
class FakeHuggingFace:
    #: (repo, path) → content.
    files: dict[tuple[str, str], bytes] = field(default_factory=dict)
    gated: set[str] = field(default_factory=set)
    #: Seconds to wait per 256 KiB served (to make pausing possible).
    delay: float = 0.0
    #: Paths whose next N range responses drop halfway.
    drops: dict[str, int] = field(default_factory=dict)
    #: Paths served with wrong bytes (a corrupt download).
    corrupt: set[str] = field(default_factory=set)
    #: Paths answered 503 N times before working.
    busy: dict[str, int] = field(default_factory=dict)
    requests: list[Recorded] = field(default_factory=list)

    def add(self, repo: str, path: str, content: bytes) -> None:
        self.files[(repo, path)] = content

    @classmethod
    def for_catalog(cls, catalog: Any, **options: Any) -> FakeHuggingFace:
        """Serve every test file of ``catalog`` (files whose repo starts
        ``framestudio-test/``); repos named ``*gated*`` want a token."""
        fake = cls(**options)
        for file_id, entry in catalog.files.items():
            if entry.repo.startswith("framestudio-test/"):
                fake.add(entry.repo, entry.path, test_content(file_id, entry.bytes))
                if "gated" in entry.repo:
                    fake.gated.add(entry.repo)
        return fake

    # ------------------------------------------------------------ serving

    def handles(self, host: str) -> bool:
        return host in (HUB, STORAGE)

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        url = request.url
        auth = request.headers.get("authorization", "")
        self.requests.append(
            Recorded(request.method, url.host, url.path, bool(auth), request.headers.get("range"))
        )
        token = auth[7:] if auth.lower().startswith("bearer ") else ""
        if url.host == HUB and url.path == "/api/whoami-v2":
            if token.startswith(ACCEPTED):
                return httpx2.Response(200, json={"name": "test-user", "type": "user"})
            return httpx2.Response(401, json={"error": "Invalid credentials"})
        if url.host == HUB:
            return self._resolve(url.path, token)
        if url.host == STORAGE:
            return await self._storage(request)
        return httpx2.Response(404)

    def _resolve(self, path: str, token: str) -> httpx2.Response:
        match = _RESOLVE.match(path)
        if match is None or (match["repo"], match["path"]) not in self.files:
            return httpx2.Response(404, json={"error": "Entry not found"})
        repo, file_path = match["repo"], match["path"]
        if repo in self.gated and not token.startswith(ACCEPTED):
            return httpx2.Response(401, json={"error": f"Access to model {repo} is restricted."})
        content = self.files[(repo, file_path)]
        location = f"https://{STORAGE}/xet-bridge/{repo}/{file_path}?X-Amz-Signature=fake"
        return httpx2.Response(
            302,
            headers={
                "location": location,
                "x-linked-size": str(len(content)),
                "x-repo-commit": match["rev"],
            },
        )

    async def _storage(self, request: httpx2.Request) -> httpx2.Response:
        parts = request.url.path.removeprefix("/xet-bridge/").split("/", 2)
        repo, file_path = "/".join(parts[:2]), parts[2] if len(parts) > 2 else ""
        content = self.files.get((repo, file_path))
        if content is None:
            return httpx2.Response(404)
        if self.busy.get(file_path, 0) > 0:
            self.busy[file_path] -= 1
            return httpx2.Response(503)
        headers = {"accept-ranges": "bytes", "content-type": "application/octet-stream"}
        if request.method == "HEAD":
            return httpx2.Response(200, headers={**headers, "content-length": str(len(content))})
        if file_path in self.corrupt:
            content = bytes(b ^ 0xFF for b in content)
        match = _RANGE.match(request.headers.get("range", ""))
        if match is None:
            return httpx2.Response(200, headers=headers, content=self._stream(content, file_path))
        start, end = int(match[1]), min(int(match[2]), len(content) - 1)
        body = content[start : end + 1]
        headers["content-range"] = f"bytes {start}-{end}/{len(content)}"
        headers["content-length"] = str(len(body))
        return httpx2.Response(206, headers=headers, content=self._stream(body, file_path))

    async def _stream(self, body: bytes, file_path: str) -> AsyncIterator[bytes]:
        drop = self.drops.get(file_path, 0) > 0
        if drop:
            self.drops[file_path] -= 1
        for offset in range(0, len(body), CHUNK):
            if drop and offset >= len(body) // 2:
                raise httpx2.ReadError("connection dropped (fake)")
            if self.delay:
                await asyncio.sleep(self.delay)
            yield body[offset : offset + CHUNK]


def test_catalog_files() -> dict[str, dict[str, Any]]:
    """files.yaml entries for the test models, with sizes and SHA-256 of
    their generated content."""
    import hashlib

    spec = {
        # id: (repo, path, folder, size)
        "test-tiny-small": ("framestudio-test/tiny", "tiny-small.gguf", "diffusion_models", 24),
        "test-tiny-large": ("framestudio-test/tiny", "tiny-large.gguf", "diffusion_models", 40),
        "test-tiny-encoder": (
            "framestudio-test/tiny",
            "tiny-encoder.safetensors",
            "text_encoders",
            6,
        ),
        "test-tiny-vae": ("framestudio-test/tiny", "tiny-vae.safetensors", "vae", 2),
        "test-gated-weights": (
            "framestudio-test/gated",
            "gated.safetensors",
            "diffusion_models",
            5,
        ),
    }
    out = {}
    for file_id, (repo, path, folder, mib) in spec.items():
        size = mib * 1024 * 1024
        out[file_id] = {
            "repo": repo,
            "revision": "0" * 39 + "1",
            "path": path,
            "folder": folder,
            "bytes": size,
            "sha256": hashlib.sha256(test_content(file_id, size)).hexdigest(),
        }
    return out
