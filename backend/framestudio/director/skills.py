"""Director skills (plan step M6.4).

A skill is a Markdown file with YAML front-matter: a name (what ``/name``
invokes), a title, a description the Director chooses by, optional inputs,
optional allowed tools, and eval prompts (M6.6). The body is the instructions
the Director follows while the skill is active.

Bundled skills live next to this module (``skills/*.md``); the user's own go
in the data folder's ``skills/`` and win over a bundled one of the same name.
A file that does not validate is left out and reported, never fatal.

A skill becomes active when the user's message names it (``/character-sheet
@maya``) or when the Director calls ``use_skill``. While active, its
instructions join the system prompt and, if it lists tools, only those tools
(plus ``ask_user`` and ``use_skill``) are offered.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from framestudio.prompts import NAME

BUNDLED = Path(__file__).parent / "skills"
SKILL_NAME = re.compile(rf"^{NAME}$")
MAX_BODY = 20_000
#: Offered whatever a skill allows.
ALWAYS = ("ask_user", "use_skill")
_FRONT = re.compile(r"\A---\s*\n(?P<meta>.*?)\n---\s*\n(?P<body>.*)\Z", re.DOTALL)


class SkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=48)
    description: str = Field(default="", max_length=300)
    required: bool = False


class SkillEval(BaseModel):
    """A prompt that exercises the skill, and the tools a good run calls."""

    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=4000)
    expect_tools: list[str] = Field(default_factory=list)
    #: Tools a good run must not call (e.g. no generation in a planning skill).
    forbid_tools: list[str] = Field(default_factory=list)


class SkillMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=400)
    inputs: list[SkillInput] = Field(default_factory=list, max_length=8)
    #: Tools offered while it is active (None: every tool).
    tools: list[str] | None = None
    evals: list[SkillEval] = Field(default_factory=list, max_length=20)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not SKILL_NAME.match(value) or value != value.lower():
            raise ValueError(
                "use lowercase letters, digits, - and _ (start with a letter or digit)"
            )
        return value


class Skill(BaseModel):
    name: str
    title: str
    description: str
    inputs: list[SkillInput]
    tools: list[str] | None
    evals: list[SkillEval]
    source: Literal["bundled", "user"]
    #: The instructions (Markdown).
    body: str
    file: str


class SkillProblem(BaseModel):
    file: str
    problems: list[str]


class SkillError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def parse_skill(
    text: str, source: Literal["bundled", "user"], file: str, tools: set[str] | None = None
) -> Skill:
    """A skill from its file's text; SkillError lists what is wrong."""
    match = _FRONT.match(text.replace("\r\n", "\n"))
    if match is None:
        raise SkillError(["the file must start with front-matter between --- lines"])
    try:
        data = yaml.safe_load(match["meta"]) or {}
    except yaml.YAMLError as exc:
        raise SkillError([f"the front-matter is not valid YAML: {exc}"]) from None
    if not isinstance(data, dict):
        raise SkillError(["the front-matter must be a mapping of keys to values"])
    try:
        meta = SkillMeta.model_validate(data)
    except ValidationError as exc:
        raise SkillError(
            [
                f"{'.'.join(str(p) for p in e['loc']) or 'front-matter'}: {e['msg']}"
                for e in exc.errors(include_url=False)
            ]
        ) from None
    body = match["body"].strip()
    problems = []
    if not body:
        problems.append("the instructions (after the front-matter) are empty")
    if len(body) > MAX_BODY:
        problems.append(f"the instructions are longer than {MAX_BODY} characters")
    if tools is not None:
        named = {
            *(meta.tools or []),
            *(t for e in meta.evals for t in e.expect_tools + e.forbid_tools),
        }
        unknown = sorted(named - tools)
        if unknown:
            problems.append(f"unknown tools: {', '.join(unknown)}")
        for index, check in enumerate(meta.evals):
            if meta.tools is not None:
                outside = sorted(set(check.expect_tools) - set(meta.tools) - set(ALWAYS))
                if outside:
                    names = ", ".join(outside)
                    problems.append(
                        f"evals.{index}: expects tools the skill does not allow: {names}"
                    )
    if problems:
        raise SkillError(problems)
    return Skill(
        name=meta.name,
        title=meta.title,
        description=meta.description,
        inputs=meta.inputs,
        tools=meta.tools,
        evals=meta.evals,
        source=source,
        body=body,
        file=file,
    )


@dataclass
class SkillSet:
    skills: dict[str, Skill] = field(default_factory=dict)
    problems: list[SkillProblem] = field(default_factory=list)

    def get(self, name: str) -> Skill | None:
        return self.skills.get(name.lstrip("/").lower())

    def names(self) -> set[str]:
        return set(self.skills)


def load_skills(user_dir: Path | None, tools: set[str] | None = None) -> SkillSet:
    """Bundled skills, then the user's (which win on a shared name)."""
    out = SkillSet()
    sources: list[tuple[Path, Literal["bundled", "user"]]] = [(BUNDLED, "bundled")]
    if user_dir is not None and user_dir.is_dir():
        sources.append((user_dir, "user"))
    for directory, source in sources:
        for path in sorted(directory.glob("*.md")):
            label = path.name if source == "bundled" else str(path)
            try:
                skill = parse_skill(path.read_text(encoding="utf-8"), source, label, tools)
            except (SkillError, OSError, UnicodeDecodeError) as exc:
                problems = exc.problems if isinstance(exc, SkillError) else [str(exc)]
                out.problems.append(SkillProblem(file=label, problems=problems))
                continue
            out.skills[skill.name] = skill
    return out


def instructions(skill: Skill) -> str:
    """The skill as the Director reads it while it is active."""
    lines = [f"## Active skill: {skill.title} (/{skill.name})", skill.description, ""]
    if skill.inputs:
        lines.append("Inputs (take them from the user's message; ask for required ones missing):")
        lines += [
            f"- {i.name}{' (required)' if i.required else ''}: {i.description}"
            for i in skill.inputs
        ]
        lines.append("")
    lines.append(skill.body)
    return "\n".join(lines)


def catalogue(skills: SkillSet) -> str:
    """The skills the Director may choose from, by description."""
    if not skills.skills:
        return ""
    lines = [
        "## Skills",
        "Step-by-step ways of working. When the request matches one, call use_skill with "
        "its name first, then follow it.",
    ]
    lines += [
        f"- {s.name}: {s.description}" for s in sorted(skills.skills.values(), key=lambda s: s.name)
    ]
    return "\n".join(lines)
