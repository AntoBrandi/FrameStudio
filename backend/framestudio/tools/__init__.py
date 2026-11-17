"""The tools the Director and the REST API share (plan step M6.1).

``registry()`` is the one list of tools; see :mod:`framestudio.tools.base`.
"""

from __future__ import annotations

from functools import cache

from framestudio.tools import element_tools, generate_tools, library_tools, story_tools
from framestudio.tools.base import (
    PERMISSIONS,
    Permission,
    Registry,
    SpendEstimate,
    Tool,
    ToolContext,
    ToolError,
    ToolInfo,
    ToolOutcome,
    llm_schema,
)

__all__ = [
    "PERMISSIONS",
    "Permission",
    "Registry",
    "SpendEstimate",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolInfo",
    "ToolOutcome",
    "llm_schema",
    "registry",
]


@cache
def registry() -> Registry:
    return Registry(
        [
            *library_tools.TOOLS,
            *element_tools.TOOLS,
            *generate_tools.TOOLS,
            *story_tools.TOOLS,
        ]
    )
