"""Workflow templates and the binding layer (plan step M3.3).

A template is a ComfyUI workflow in API format (``templates/<name>.json``)
whose values may be placeholders, ``"{{name}}"``, replaced by typed values
(the prompt, the seed, sizes, model file names). Nodes can carry a role in
``_meta`` that the binding adapts to the variant and the machine:

- ``diffusion_loader``: ``UNETLoader`` for safetensors, ``UnetLoaderGGUF``
  (ComfyUI-GGUF) for GGUF files;
- ``vae_decode``: ``VAEDecodeTiled`` where the launch plan asks for tiles.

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
_PLACEHOLDER = re.compile(r"^\{\{(\w+)\}\}$")

#: Picture sizes per aspect ratio, about one megapixel, multiples of 64.
SIZES: dict[str, tuple[int, int]] = {
    "1:1": (1024, 1024),
    "16:9": (1344, 768),
    "9:16": (768, 1344),
    "4:3": (1152, 896),
    "3:4": (896, 1152),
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
    for node_id, node in workflow.items():
        role = node.pop("_meta", {}).get("role")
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
    unused = set(values) - used
    if unused:
        raise BindingError(f"The template has no place for {', '.join(sorted(unused))}.")
    return out


def size_for(aspect: str | None) -> tuple[int, int]:
    return SIZES.get(aspect or "1:1", SIZES["1:1"])
