"""Refresh framestudio/local_models/files.yaml from the Hugging Face API (M3.2).

A developer tool, not part of the app (the app never calls Hugging Face from
here; downloads go through framestudio.net in M3.4). For each file it records
the repository's current revision, the exact size and the SHA-256 the
Hub reports for the LFS object, so downloads can be pinned and verified.

    uv run python scripts/hf_files.py                 # re-pin every file to its repo's main
    uv run python scripts/hf_files.py --only ltx25-q4km,ltx25-text
    uv run python scripts/hf_files.py --add new-id=owner/repo:path/in/repo.gguf:diffusion_models

Then review the diff: a changed sha256 means the file itself changed.
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path
from typing import Any

import yaml

FILES = Path(__file__).resolve().parents[1] / "framestudio" / "local_models" / "files.yaml"
API = "https://huggingface.co/api/models"
HEADER = """\
# Model files for local models (plan step M3.2): where each comes from, its
# exact size and SHA-256, pinned to a repository revision so a download is
# reproducible. Generated from the Hugging Face API (do not edit by hand;
# refresh with backend/scripts/hf_files.py when a variant changes).
# `folder` is the ComfyUI model folder (llm: the llama.cpp models folder).
"""


def get(url: str) -> Any:
    if not url.startswith(f"{API}/"):
        raise ValueError(f"Only the Hugging Face API is read, not {url}")
    headers = {"User-Agent": "framestudio-catalog-tool"}
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 - https, checked above
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
        return json.load(response)


def resolve(repo: str, path: str) -> dict[str, Any]:
    revision = get(f"{API}/{repo}")["sha"]
    tree = get(f"{API}/{repo}/tree/{revision}?recursive=true")
    entry = next((f for f in tree if f.get("path") == path), None)
    if entry is None:
        raise SystemExit(f"{repo} has no file {path} at {revision}")
    sha = (entry.get("lfs") or {}).get("oid")
    if not sha:
        raise SystemExit(f"{repo}/{path} is not an LFS file; no SHA-256 to pin")
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        # Gated repositories answer anonymous readers with a masked oid.
        raise SystemExit(f"{repo}/{path}: the Hub hid its SHA-256 ({sha[:8]}…); gated repo?")
    return {"revision": revision, "bytes": entry["size"], "sha256": sha}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="comma-separated file ids to refresh")
    parser.add_argument("--add", action="append", default=[], help="id=repo:path:folder")
    args = parser.parse_args()
    files: dict[str, dict[str, Any]] = yaml.safe_load(FILES.read_text())["files"]
    for spec in args.add:
        file_id, _, rest = spec.partition("=")
        repo, path, folder = rest.split(":", 2)
        files[file_id] = {"repo": repo, "path": path, "folder": folder}
    wanted = set(args.only.split(",")) if args.only else set(files)
    wanted |= {spec.partition("=")[0] for spec in args.add}
    for file_id in sorted(wanted):
        entry = files[file_id]
        fresh = resolve(entry["repo"], entry["path"])
        if entry.get("sha256") and entry["sha256"] != fresh["sha256"]:
            print(f"{file_id}: the file changed upstream (sha256 differs)")
        files[file_id] = {
            "repo": entry["repo"],
            "revision": fresh["revision"],
            "path": entry["path"],
            "folder": entry["folder"],
            "bytes": fresh["bytes"],
            "sha256": fresh["sha256"],
        }
        print(f"{file_id}: {fresh['bytes'] / 1e9:.2f} GB at {fresh['revision'][:10]}")
    body = yaml.safe_dump({"files": files}, sort_keys=False, width=120)
    FILES.write_text(HEADER + body, encoding="utf-8")


if __name__ == "__main__":
    main()
