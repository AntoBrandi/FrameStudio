"""The offline Director (decision D8): what the scripted model answers when
the Director's tools are offered and no real model is connected
(FRAMESTUDIO_FAKE_PROVIDERS). It follows the plan's M6 demo: read the brief,
make elements for the names in a pasted script, write a shot list, ask two
questions, then make a keyframe (which the user approves) and look at it.

It reacts only to the conversation, like a real model, so every card of the
Director panel can be tried and tested end to end without a key.
"""

from __future__ import annotations

import json
import re
from typing import Any

from framestudio.llm.base import ChatRequest, ToolCall, ToolResult
from framestudio.llm.fake import Turn

STOP = {
    "The", "A", "An", "And", "But", "Then", "She", "He", "They", "It", "We", "I", "In", "On",
    "At", "Int", "Ext", "Night", "Day", "Rain", "Later", "Cut", "Fade", "Close", "Wide",
    "Her", "His", "Their", "There", "When", "As", "Outside", "Inside", "Scene",
}  # fmt: skip
LOOKS = ["Film noir", "Warm 1970s", "Clean digital"]


def _call(tool: str, /, **args: Any) -> ToolCall:
    return ToolCall("", tool, args)


def _user_text(request: ChatRequest) -> str:
    for message in reversed(request.messages):
        if (
            message.role == "user"
            and message.text
            and not any(isinstance(p, ToolResult) for p in message.parts)
        ):
            return re.sub(r"^/[\w-]+\s*", "", message.text.strip())  # a leading /skill
    return ""


def _results(request: ChatRequest) -> dict[str, Any]:
    names: dict[str, str] = {}
    for message in request.messages:
        for call in message.tool_calls:
            names[call.id] = call.name
    out: dict[str, Any] = {}
    last = request.messages[-1]
    for part in last.parts:
        if isinstance(part, ToolResult):
            name = names.get(part.call_id, "")
            if part.is_error:
                out[name] = {"error": part.content}
            else:
                try:
                    out[name] = json.loads(part.content)
                except json.JSONDecodeError:
                    out[name] = {"error": part.content}
    return out


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 3]


def _names(text: str, known: set[str]) -> list[str]:
    """Characters: capitalized words, and screenplay cues in capitals, outside
    scene headings (INT. DINER - NIGHT)."""
    body = "\n".join(
        line
        for line in text.splitlines()
        if not re.match(r"\s*(INT|EXT)\b|\s*[A-Z0-9 .\-]+$", line)
        or re.fullmatch(r"\s*[A-Z]{3,}\s*", line)
    )
    found: list[str] = []
    for word in re.findall(r"\b[A-Z][a-z]{2,}\b|\b[A-Z]{3,}\b", body):
        name = word.capitalize()
        if name in STOP or name.lower() in known or name in found:
            continue
        found.append(name)
    return found[:2]


def _shot_list(script: str, handles: dict[str, str]) -> list[dict[str, Any]]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", script) if p.strip()] or [script]
    scenes = []
    for index, paragraph in enumerate(paragraphs[:3]):
        lines = paragraph.splitlines()
        heading = lines[0].strip() if lines and lines[0].isupper() else f"Scene {index + 1}"
        body = " ".join(lines[1:] if heading == lines[0].strip() else lines)
        sentences = _sentences(body) or [body.strip() or paragraph]
        shots = []
        for number, sentence in enumerate(sentences[:3]):
            prompt = sentence.rstrip(".")
            for name, handle in handles.items():
                prompt = re.sub(rf"\b{re.escape(name)}\b", f"@{handle}", prompt, flags=re.I)
            words = re.sub(r"@\S+", "", sentence).split()
            shots.append(
                {
                    "title": " ".join(words[:4]).rstrip(".,") or f"Shot {number + 1}",
                    "prompt": prompt,
                    "notes": sentence,
                    "duration": 5,
                }
            )
        scenes.append({"title": heading.title()[:120], "summary": paragraph[:300], "shots": shots})
    return scenes


def _skill(request: ChatRequest) -> str | None:
    """The title of the skill the Director follows now (M6.4), if any."""
    found = re.search(r"^## Active skill: (.+?) \(/", request.system or "", re.M)
    return found.group(1) if found else None


def director_demo(request: ChatRequest) -> Turn:
    last = request.messages[-1]
    if not any(isinstance(p, ToolResult) for p in last.parts):
        text = last.text.strip()
        skill = _skill(request)
        if re.search(r"\banimat", text, re.I) and not skill:
            return Turn(
                "Animating the shots with an approved keyframe.",
                tool_calls=(_call("animate_shots"),),
            )
        if skill:
            return Turn(
                f"Following the {skill} skill. I'll read the brief and the elements first.",
                tool_calls=(_call("read_brief"), _call("list_elements")),
                reasoning=f"The user started the {skill} skill: its steps come first.",
            )
        if len(text) < 40 and not re.search(r"\b(plan|script|shot|make|keyframe)", text, re.I):
            return Turn(
                "I'm the offline Director. Paste a script (a page or a few lines) and I will "
                "make its characters into elements, write a shot list, ask you two questions "
                "and make the first keyframe."
            )
        return Turn(
            "I'll read the brief and the elements first.",
            tool_calls=(_call("read_brief"), _call("list_elements")),
            reasoning=(
                "A script to plan. The brief and the existing elements come first, so new "
                "characters do not duplicate ones the project already has."
            ),
        )
    got = _results(request)
    script = _user_text(request)
    if "list_elements" in got:
        known = {e["handle"] for e in got["list_elements"].get("elements", [])}
        names = _names(script, known)
        if names:
            calls = tuple(
                _call(
                    "create_element",
                    name=name,
                    category="character",
                    description=f"{name}, as the script describes them.",
                )
                for name in names
            )
            return Turn(
                f"Making {', '.join(names)} into elements.",
                tool_calls=calls,
                reasoning="Named characters become elements so every shot keeps them the same.",
            )
        return _write(script, {})
    if "create_element" in got:
        handles = {}
        for message in request.messages:
            for part in message.parts:
                if isinstance(part, ToolResult) and '"handle"' in part.content:
                    try:
                        made = json.loads(part.content)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(made, dict) and "handle" in made and "name" in made:
                        handles[made["name"]] = made["handle"]
        return _write(script, handles)
    if "write_shot_list" in got:
        board = got["write_shot_list"]
        if "error" in board:
            return Turn(f"The shot list was refused: {board['error']}")
        count = sum(len(s["shots"]) for s in board.get("scenes", []))
        return Turn(
            f"The storyboard has {len(board.get('scenes', []))} scene(s) and {count} shot(s). "
            "Two questions before I make keyframes.",
            tool_calls=(
                _call(
                    "ask_user",
                    title="Before the keyframes",
                    questions=[
                        {"question": "Which look should the film have?", "options": LOOKS},
                        {"question": "How many keyframes per shot?", "options": ["1", "2"]},
                    ],
                ),
            ),
        )
    if "ask_user" in got:
        if "make_keyframes" not in {t.name for t in request.tools}:
            return Turn(
                "The storyboard is ready. This skill stops before generating: make keyframes "
                "from the storyboard when you are happy with it."
            )
        answers = {a["question"]: a for a in got["ask_user"].get("answers", [])}
        look = answers.get("Which look should the film have?", {})
        count = answers.get("How many keyframes per shot?", {})
        choice = (look.get("choices") or [LOOKS[0]])[0]
        number = int((count.get("choices") or ["1"])[0]) if not count.get("skipped") else 1
        shot = _first_shot(request)
        prompt = shot["prompt"] if shot else (_sentences(script) or ["A first frame"])[0]
        return Turn(
            f"1. {prompt}\n\nMaking {number} keyframe(s) for every shot, in a "
            f"{choice.lower()} look. Approve it to start.",
            tool_calls=(_call("make_keyframes", count=max(1, min(number, 4))),),
        )
    if "make_keyframes" in got:
        made = got["make_keyframes"]
        if "error" in made or not made.get("generations"):
            return Turn("Nothing was made. Tell me what to change and I'll try again.")
        job = made["generations"][0]["job_id"]
        return Turn(
            f"Keyframes started for {len(made['shot_ids'])} shot(s); waiting for the first.",
            tool_calls=(_call("get_job", job_id=job, wait_seconds=60),),
        )
    if "animate_shots" in got:
        made = got["animate_shots"]
        if "error" in made or not made.get("generations"):
            return Turn(
                "Nothing to animate yet: approve one keyframe per shot on the storyboard first."
            )
        return Turn(
            f"Clips for {len(made['shot_ids'])} shot(s) are on the way. Play the rough cut on "
            "the storyboard when they are in."
        )
    if "get_job" in got:
        state = got["get_job"]
        done = [g["asset_id"] for g in state.get("generations", []) if g.get("asset_id")]
        if not done:
            return Turn(
                f"The keyframe did not come out: {state.get('error') or state.get('state')}."
            )
        return Turn(tool_calls=(_call("view_image", asset_id=done[0]),))
    if "view_image" in got:
        return Turn(
            "Keyframe 1 is in the project. Approve one keyframe per shot on the storyboard "
            "(or reject the ones that miss), then ask me to animate."
        )
    return Turn("Done.")


def _write(script: str, handles: dict[str, str]) -> Turn:
    return Turn(
        "Writing the shot list.",
        tool_calls=(_call("write_shot_list", scenes=_shot_list(script, handles)),),
    )


def _first_shot(request: ChatRequest) -> dict[str, Any] | None:
    for message in reversed(request.messages):
        for part in message.parts:
            if isinstance(part, ToolResult) and '"scenes"' in part.content:
                try:
                    board = json.loads(part.content)
                    return board["scenes"][0]["shots"][0]  # type: ignore[no-any-return]
                except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                    continue
    return None
