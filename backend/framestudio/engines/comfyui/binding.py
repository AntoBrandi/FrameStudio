"""Workflow templates and the binding layer (plan step M3.3).

A template is a ComfyUI workflow in API format (``templates/<name>.json``)
whose values may be placeholders, ``"{{name}}"``, replaced by typed values
(the prompt, the seed, sizes, model file names). Nodes can carry a role in
``_meta`` that the binding adapts to the variant and the machine:

- ``diffusion_loader``: ``UNETLoader`` for safetensors, ``UnetLoaderGGUF``
  (ComfyUI-GGUF) for GGUF files;
- ``vae_decode``: ``VAEDecodeTiled`` where the launch plan asks for tiles.

A node with ``"optional": "<name>"`` in ``_meta`` is kept only when that value
is given (not None), such as the start picture of an image-to-video
workflow; inputs linked to a dropped node are removed with it, unless the
node names a ``"passthrough"`` input: then links to it go to whatever feeds
that input (an image-to-video step that hands its latent on unchanged).
``_meta`` is removed before the workflow is sent. The Z-Image Turbo template
follows Comfy-Org's ``image_z_image_turbo.json`` (workflow_templates).
"""

from __future__ import annotations

import copy
import json
import re
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

TEMPLATES = Path(__file__).with_name("templates")
#: Frames per second of local video models (Wan 2.2 and LTX-2 run at 24).
FPS = 24
_PLACEHOLDER = re.compile(r"^\{\{(\w+)\}\}$")

#: Picture sizes per aspect ratio, about one megapixel, multiples of 32 (the
#: image models need 16), each within 3% of its ratio.
SIZES: dict[str, tuple[int, int]] = {
    "1:1": (1024, 1024),
    "16:9": (1344, 768),
    "9:16": (768, 1344),
    "4:3": (1152, 864),
    "3:4": (864, 1152),
    "21:9": (1536, 640),
}


class BindingError(ValueError):
    pass


@cache
def template(name: str) -> dict[str, Any]:
    path = TEMPLATES / f"{name}.json"
    if not path.is_file():
        raise BindingError(f"No workflow template named {name}.")
    return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _fill(value: Any, values: dict[str, Any], used: set[str]) -> Any:
    if isinstance(value, str):
        match = _PLACEHOLDER.match(value)
        if match:
            name = match[1]
            if name not in values:
                raise BindingError(f"The template needs a value for {name}.")
            used.add(name)
            return values[name]
        return value
    if isinstance(value, list):
        return [_fill(v, values, used) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, values, used) for k, v in value.items()}
    return value


def bind(name: str, values: dict[str, Any], *, tiled_vae: bool = False) -> dict[str, Any]:
    """The workflow for ``values`` (see the module notes)."""
    workflow = copy.deepcopy(template(name))
    used: set[str] = set()
    out: dict[str, Any] = {}
    dropped: dict[str, Any] = {}  # node id -> the link that replaces it (or None)
    for node_id, node in workflow.items():
        meta = node.pop("_meta", {})
        role = meta.get("role")
        optional = meta.get("optional")
        if optional is not None:
            used.add(optional)
            if values.get(optional) is None:
                through = meta.get("passthrough")
                dropped[node_id] = node["inputs"][through] if through else None
                continue
        node["inputs"] = _fill(node["inputs"], values, used)
        if role == "diffusion_loader":
            file_name = str(node["inputs"]["unet_name"])
            if PurePosixPath(file_name).suffix == ".gguf":
                node["class_type"] = "UnetLoaderGGUF"
                node["inputs"] = {"unet_name": file_name}
        elif role == "vae_decode" and tiled_vae:
            node["class_type"] = "VAEDecodeTiled"
            node["inputs"] = {
                **node["inputs"],
                "tile_size": 512,
                "overlap": 64,
                "temporal_size": 64,
                "temporal_overlap": 8,
            }
        out[node_id] = node

    def route(value: Any) -> Any:
        """A link to a dropped node: where it leads now (None: nowhere)."""
        seen = 0
        while _is_link(value) and value[0] in dropped and seen <= len(dropped):
            value, seen = dropped[value[0]], seen + 1
        return value

    for node in out.values():
        inputs = {}
        for key, value in node["inputs"].items():
            value = route(value) if _is_link(value) else value
            if value is not None:
                inputs[key] = value
        node["inputs"] = inputs
    unused = {k for k, v in values.items() if v is not None} - used
    if unused:
        raise BindingError(f"The template has no place for {', '.join(sorted(unused))}.")
    return out


def _is_link(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)


def placeholders(name: str) -> set[str]:
    """Every value ``name`` takes: its placeholders and optional nodes."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, str):
            match = _PLACEHOLDER.match(value)
            if match:
                found.add(match[1])
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)

    for node in template(name).values():
        walk(node["inputs"])
        optional = (node.get("_meta") or {}).get("optional")
        if optional:
            found.add(optional)
    return found


#: Video sizes per resolution and aspect ratio (multiples of 32, as Wan's
#: latent nodes require).
VIDEO_SIZES: dict[str, dict[str, tuple[int, int]]] = {
    "480p": {"16:9": (832, 480), "9:16": (480, 832), "1:1": (640, 640)},
    "720p": {"16:9": (1280, 704), "9:16": (704, 1280), "1:1": (960, 960)},
}


def video_size_for(resolution: str | None, aspect: str | None) -> tuple[int, int]:
    """720p unless the model offers drafts at 480p (its ``resolution`` param)."""
    sizes = VIDEO_SIZES.get(resolution or "720p", VIDEO_SIZES["720p"])
    return sizes.get(aspect or "16:9", sizes["16:9"])


def size_for(aspect: str | None) -> tuple[int, int]:
    return SIZES.get(aspect or "1:1", SIZES["1:1"])


def frames_for(duration: object) -> int:
    """Frames of a clip of ``duration`` seconds: 24 a second plus the first
    (4k+1 for Wan, 8k+1 for LTX)."""
    return max(1, int(duration or 2)) * FPS + 1
