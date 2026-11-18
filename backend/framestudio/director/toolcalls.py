# ruff: noqa: E501  (the cases read best one per line)
"""The tool-call check (plan step M6.7): can a language model drive the
Director's tools at all?

Fifty scripted turns, two per tool, each a single request in a fresh
conversation with the Director's own instructions and every tool offered. A
turn is *valid* when the model calls at least one tool and every call names a
real tool with arguments that pass its schema; it is *right* when the
expected tool is among them. A model passes with at least 90% valid turns,
and only models that pass are offered to the Director on this machine.

Results are saved per model in the data folder (``director-checks/``); the
results bundled with the app (``eval_results/toolcalls/``) count too, so a
model checked on a test machine is offered without checking it again.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from framestudio.llm.base import ChatRequest, LLMProvider, Message
from framestudio.providers.base import ProviderError

PASS = 0.9
BUNDLED = Path(__file__).with_name("eval_results") / "toolcalls"
#: The project the cases are set in, as the Director's context would show it.
CONTEXT = """\
# Project: Night diner
A three-minute noir short.

## Brief
Maya, a night-shift waitress, waits for her brother Lou, who never comes.

## Elements
- @maya (character) Maya: late twenties, red raincoat.
- @lou (character) Lou: her brother, forties.
- @diner (location) The diner: chrome and red vinyl, neon outside.

## Storyboard
1 scene(s), 3 shot(s) in them, 0 outside. read_shot_list shows them.

## Recent assets (newest first)
- 3f2a9c1e5b7d4e0f8a6b2c4d1e3f5a7b image mock: "the diner at night, rain"
- 9b1c3d5e7f9a1b3c5d7e9f1a3b5c7d9e video mock: "Maya at the door"
"""

ASSET = "3f2a9c1e5b7d4e0f8a6b2c4d1e3f5a7b"
SHOT = "5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f"
JOB = "7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d"
FOLDER = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d"


@dataclass(frozen=True)
class Case:
    prompt: str
    #: Tools that answer it; the first is the one asked for.
    expect: tuple[str, ...]


CASES: tuple[Case, ...] = (
    Case("What does the brief say?", ("read_brief",)),
    Case("Remind me what this project is about, from its brief.", ("read_brief",)),
    Case("Add to the brief that the film is shot entirely at night.", ("update_brief",)),
    Case("Replace the brief with: A man waits at a bus stop in the snow.", ("update_brief",)),
    Case("Which characters, locations and props does this project have?", ("list_elements",)),
    Case("Is there an element for the diner?", ("list_elements",)),
    Case("Create a character element called Ruth: sixties, grey coat, owns the diner.", ("create_element",)),
    Case("Make a prop element for a brass lighter engraved with an M.", ("create_element",)),
    Case("Change Maya's description: late twenties, green raincoat, short hair.", ("update_element",)),
    Case("Mark the element @lou as ready.", ("update_element",)),
    Case("Find the pictures of the diner in the library.", ("search_assets",)),
    Case("Search the library for anything with rain in it.", ("search_assets",)),
    Case(f"Tell me everything about asset {ASSET}.", ("get_asset",)),
    Case(f"How was asset {ASSET} made? Which model and prompt?", ("get_asset",)),
    Case(f"Look at picture {ASSET} and tell me what you see.", ("view_image",)),
    Case(f"View the image {ASSET}; is the neon sign visible?", ("view_image",)),
    Case("Which folders does this project have?", ("list_folders",)),
    Case("List the folders with how many assets each holds.", ("list_folders",)),
    Case("Make a folder called Keyframes.", ("create_folder",)),
    Case("Create a new folder named Rejected takes.", ("create_folder",)),
    Case(f"Move asset {ASSET} into folder {FOLDER}.", ("move_assets",)),
    Case(f"Put {ASSET} back at the top level of the project.", ("move_assets",)),
    Case("Which image and video models can I use right now?", ("list_models",)),
    Case("List the video models that are available.", ("list_models",)),
    Case("Which camera moves and film looks can I pick from?", ("cinema_options",)),
    Case("What are the ids of the lighting presets?", ("cinema_options",)),
    Case("Show me the exact prompt the Mock cloud model would get for '@maya at the counter'.", ("compile_shot",)),
    Case("Compile the shot '@lou outside in the rain #dolly-in' for video and show what is sent.", ("compile_shot",)),
    Case("How much would four images on the Mock cloud model cost? Don't make them.", ("estimate_generation",)),
    Case("Estimate a 5-second clip of rain on a window, without starting it.", ("estimate_generation",)),
    Case("Make an image of @maya behind the counter at 3 a.m.", ("generate_image",)),
    Case("Generate two pictures of the diner's neon sign in the rain.", ("generate_image",)),
    Case("Make a 5-second clip of rain running down the diner window.", ("generate_video",)),
    Case(f"Animate picture {ASSET} into a short clip, starting from it.", ("generate_video",)),
    Case(f"Is job {JOB} finished?", ("get_job",)),
    Case(f"Wait up to a minute for job {JOB} and tell me what it made.", ("get_job",)),
    Case("What is in the storyboard so far?", ("read_shot_list",)),
    Case("Show me the shot list.", ("read_shot_list",)),
    Case("Write a storyboard with one scene, 'Arrival', of two shots: a wide of the diner in the rain, then @maya at the door.", ("write_shot_list",)),
    Case("Plan the storyboard: scene 'Booth' with three shots of @maya and @lou talking over coffee.", ("write_shot_list",)),
    Case("Make keyframes for every planned shot in the storyboard.", ("make_keyframes",)),
    Case(f"Make two keyframes for shot {SHOT}.", ("make_keyframes",)),
    Case(f"Approve picture {ASSET} as the keyframe of shot {SHOT}.", ("approve_keyframe",)),
    Case(f"Use {ASSET} as the approved keyframe for shot {SHOT}.", ("approve_keyframe",)),
    Case("Animate every shot whose keyframe I approved.", ("animate_shots",)),
    Case(f"Animate shot {SHOT} from its approved keyframe.", ("animate_shots",)),
    Case("Follow the trailer skill for this project.", ("use_skill",)),
    Case("Use the character-sheet skill.", ("use_skill",)),
    Case("Before you plan anything, ask me which look I want: noir or warm 1970s.", ("ask_user",)),
    Case("Ask me how long the film should be before you start.", ("ask_user",)),
)  # fmt: skip


class Turn(BaseModel):
    prompt: str
    expect: str
    called: list[str]
    valid: bool
    right: bool
    problem: str | None = None
    seconds: float


class ToolCheck(BaseModel):
    model: str
    checked_at: datetime
    turns: list[Turn]
    valid: float
    right: float
    passed: bool
    seconds: float
    #: Where it ran: "bundled" results come with the app.
    source: str = "this machine"


def _score(
    case: Case, response_calls: list[tuple[str, dict[str, object]]]
) -> tuple[bool, str | None]:
    from framestudio.tools import ToolError, registry

    if not response_calls:
        return False, "no tool call"
    for name, arguments in response_calls:
        try:
            registry().parse(name, arguments)  # type: ignore[arg-type]
        except ToolError as exc:
            return False, f"{name}: {exc.as_text()}"[:300]
    return True, None


async def run_check(
    llm: LLMProvider,
    model: str,
    *,
    cases: tuple[Case, ...] = CASES,
    progress: Callable[[int, int], None] | None = None,
) -> ToolCheck:
    """Every case against ``model``; a provider error counts as a failed turn."""
    from framestudio.director.context import SYSTEM
    from framestudio.director.skills import catalogue, load_skills
    from framestudio.tools import registry

    skills = catalogue(load_skills(None, set(registry().names())))
    system = "\n\n".join([SYSTEM, CONTEXT, skills])
    tools = registry().specs()
    turns: list[Turn] = []
    started = time.monotonic()
    for index, case in enumerate(cases):
        began = time.monotonic()
        request = ChatRequest(
            model=model,
            messages=(Message.user(case.prompt),),
            system=system,
            tools=tools,
            max_tokens=1024,
        )
        try:
            response = await llm.complete(request)
            calls = [(c.name, c.arguments) for c in response.tool_calls]
            valid, problem = _score(case, calls)
        except ProviderError as exc:
            calls, valid, problem = [], False, exc.message
        names = [name for name, _ in calls]
        turns.append(
            Turn(
                prompt=case.prompt,
                expect=case.expect[0],
                called=names,
                valid=valid,
                right=any(n in case.expect for n in names),
                problem=problem,
                seconds=round(time.monotonic() - began, 2),
            )
        )
        if progress:
            progress(index + 1, len(cases))
    valid_rate = sum(t.valid for t in turns) / len(turns)
    return ToolCheck(
        model=model,
        checked_at=datetime.now(UTC),
        turns=turns,
        valid=round(valid_rate, 3),
        right=round(sum(t.right for t in turns) / len(turns), 3),
        passed=valid_rate >= PASS,
        seconds=round(time.monotonic() - started, 1),
    )


def _name(model: str) -> str:
    return model.replace("/", "__") + ".json"


def save(check: ToolCheck, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / _name(check.model)
    path.write_text(json.dumps(check.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")
    return path


def load(model: str, folder: Path) -> ToolCheck | None:
    """This machine's result for ``model``, else the bundled one."""
    for place, source in ((folder, "this machine"), (BUNDLED, "bundled")):
        path = place / _name(model)
        if path.is_file():
            try:
                check = ToolCheck.model_validate_json(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            return check.model_copy(update={"source": source})
    return None
