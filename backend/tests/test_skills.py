"""M6.4: Director skills. Files parse and validate (bundled and the user's);
``/name`` in a message starts one, visibly; the Director can choose one with
use_skill; an active skill's instructions reach the model and its tool list
narrows what is offered and what may run. Each bundled skill's eval prompts
activate it with the tools they expect."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from framestudio.director.skills import (
    BUNDLED,
    SkillError,
    load_skills,
    parse_skill,
)
from framestudio.llm.base import ChatRequest, ToolCall, ToolResult
from framestudio.llm.fake import FakeLLM, Turn
from framestudio.tools import registry

from .test_director import client_for, new_session, say, settle
from .test_library import services_of

TOOLS = set(registry().names())
EXPECTED = {
    "character-sheet",
    "location-set",
    "prop-turnaround",
    "script-to-shotlist",
    "shot-coverage",
    "trailer",
}

GOOD = """---
name: storyboard-pass
title: Storyboard pass
description: Tidy the storyboard.
inputs:
  - name: scene
    required: true
tools: [read_shot_list, write_shot_list]
evals:
  - prompt: "/storyboard-pass scene one"
    expect_tools: [read_shot_list]
---
Read the shot list, then rewrite it with shorter titles.
"""


def write(folder: Path, name: str, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ parsing


def test_the_bundled_skills_are_valid() -> None:
    skills = load_skills(None, TOOLS)
    assert skills.problems == []
    assert set(skills.skills) == EXPECTED
    assert {p.stem for p in BUNDLED.glob("*.md")} == EXPECTED  # file name = skill name
    for skill in skills.skills.values():
        assert skill.source == "bundled" and len(skill.body) > 200
        assert skill.evals, f"{skill.name} has no eval prompt"
        for check in skill.evals:
            assert check.prompt.startswith(f"/{skill.name}")


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("no front matter", "front-matter between ---"),
        ("---\nname: [unclosed\n---\nbody", "not valid YAML"),
        ("---\n- a list\n---\nbody", "must be a mapping"),
        ("---\nname: Bad Name\ntitle: T\ndescription: D\n---\nbody", "name: Value error"),
        ("---\nname: ok\ntitle: T\n---\nbody", "description: Field required"),
        ("---\nname: ok\ntitle: T\ndescription: D\ncolour: red\n---\nbody", "colour: Extra inputs"),
        (
            "---\nname: ok\ntitle: T\ndescription: D\n---\n   \n",
            "instructions (after the front-matter) are empty",
        ),
        ("---\nname: ok\ntitle: T\ndescription: D\ntools: [fly]\n---\nbody", "unknown tools: fly"),
        (
            "---\nname: ok\ntitle: T\ndescription: D\ntools: [read_brief]\nevals:\n"
            "  - prompt: x\n    expect_tools: [generate_image]\n---\nbody",
            "expects tools the skill does not allow: generate_image",
        ),
    ],
)
def test_bad_skill_files_say_what_is_wrong(text: str, problem: str) -> None:
    with pytest.raises(SkillError) as caught:
        parse_skill(text, "user", "x.md", TOOLS)
    assert any(problem in p for p in caught.value.problems), caught.value.problems


def test_user_skills_join_and_win_and_bad_ones_are_reported(tmp_path: Path) -> None:
    folder = tmp_path / "skills"
    write(folder, "pass.md", GOOD)
    write(
        folder,
        "trailer.md",
        GOOD.replace("storyboard-pass", "trailer").replace("Storyboard pass", "My trailer"),
    )
    write(folder, "broken.md", "---\nname: broken\n---\n")
    skills = load_skills(folder, TOOLS)
    assert skills.skills["storyboard-pass"].source == "user"
    assert skills.skills["trailer"].title == "My trailer"
    assert skills.skills["character-sheet"].source == "bundled"
    (problem,) = skills.problems
    assert problem.file.endswith("broken.md") and problem.problems


def test_the_skills_endpoint(tmp_path: Path) -> None:
    with client_for(tmp_path, FakeLLM()) as api:
        services = services_of(api)
        write(services.paths.skills, "pass.md", GOOD)
        write(services.paths.skills, "broken.md", "nothing")
        body = api.get("/api/director/skills").json()
        assert body["folder"] == str(services.paths.skills)
        names = {s["name"]: s for s in body["skills"]}
        assert set(names) == EXPECTED | {"storyboard-pass"}
        assert names["storyboard-pass"]["source"] == "user"
        assert names["trailer"]["tools"] and "write_shot_list" in names["trailer"]["tools"]
        assert [p["file"].rsplit("/", 1)[-1] for p in body["problems"]] == ["broken.md"]


# ------------------------------------------------------------------ in a session


def test_slash_skill_is_visible_and_changes_what_the_model_gets(tmp_path: Path) -> None:
    llm = FakeLLM(default=None, script=[Turn("Planning.")])
    with client_for(tmp_path, llm) as api:
        session = new_session(api)
        done = say(api, session["id"], "/script-to-shotlist INT. DINER - NIGHT. Maya waits.")
        first = done["messages"][0]
        assert first["parts"][0] == {
            **first["parts"][0],
            "type": "skill",
            "name": "script-to-shotlist",
        }
        (request,) = llm.requests
        system = request.system or ""
        assert "## Active skill: Script to shot list (/script-to-shotlist)" in system
        assert "Do not generate pictures or clips" in system
        offered = {t.name for t in request.tools}
        assert "write_shot_list" in offered and "ask_user" in offered and "use_skill" in offered
        assert "generate_image" not in offered and "generate_video" not in offered
        # The next message without a skill is back to every tool, with the list of skills.
        llm.queue(Turn("Sure."))
        say(api, session["id"], "Thanks, that is all.")
        later = llm.requests[-1]
        assert "## Active skill" not in (later.system or "")
        assert "- trailer:" in (later.system or "")
        assert "generate_image" in {t.name for t in later.tools}


def test_an_unknown_slash_word_is_just_text(tmp_path: Path) -> None:
    llm = FakeLLM(default=None, script=[Turn("ok")])
    with client_for(tmp_path, llm) as api:
        session = new_session(api)
        done = say(api, session["id"], "/nonsense and black/white please")
        assert [p["type"] for p in done["messages"][0]["parts"]] == ["text"]


def test_the_director_can_choose_a_skill(tmp_path: Path) -> None:
    def follow(request: ChatRequest) -> Turn:
        result = next(p for p in request.messages[-1].parts if isinstance(p, ToolResult))
        guide = json.loads(result.content)
        assert guide["title"] == "Prop turnaround" and "neutral" in guide["instructions"]
        assert "## Active skill: Prop turnaround" in (request.system or "")
        assert "generate_video" not in {t.name for t in request.tools}
        return Turn(tool_calls=(ToolCall("", "generate_video", {"prompt": "x"}),))

    def refused(request: ChatRequest) -> Turn:
        result = next(p for p in request.messages[-1].parts if isinstance(p, ToolResult))
        assert result.is_error and "does not use generate_video" in result.content
        return Turn("Understood.")

    llm = FakeLLM(
        default=None,
        script=[
            Turn(tool_calls=(ToolCall("", "use_skill", {"name": "prop-turnaround"}),)),
            follow,
            refused,
        ],
    )
    with client_for(tmp_path, llm) as api:
        session = new_session(api)
        done = say(api, session["id"], "Make the brass lighter consistent.")
        assert done["status"] == "idle"
        names = [(c["name"], c["status"]) for m in done["messages"] for c in m["tool_calls"]]
        assert names == [("use_skill", "done"), ("generate_video", "error")]


def test_use_skill_names_the_skills_when_it_does_not_know_one(authed: TestClient) -> None:
    response = authed.post("/api/tools/use_skill", json={"name": "juggling"})
    assert response.status_code == 404
    assert "character-sheet" in response.json()["detail"]["message"]


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_each_skills_eval_prompts_activate_it(tmp_path: Path, name: str) -> None:
    """The eval prompts (run against real models in M6.6) start the skill,
    and every tool they expect is offered and none they forbid is."""
    skill = load_skills(None, TOOLS).skills[name]
    llm = FakeLLM(default=None)
    with client_for(tmp_path, llm) as api:
        session = new_session(api)
        for check in skill.evals:
            llm.queue(Turn("ok"))
            say(api, session["id"], check.prompt)
            request = llm.requests[-1]
            assert f"## Active skill: {skill.title} (/{name})" in (request.system or "")
            offered = {t.name for t in request.tools}
            assert set(check.expect_tools) <= offered
            assert not set(check.forbid_tools) & offered


def test_the_offline_director_follows_a_skill(tmp_path: Path) -> None:
    from framestudio.llm.fake import demo

    with client_for(tmp_path, FakeLLM(default=demo)) as api:
        session = new_session(api)
        sid = session["id"]
        asked = say(api, sid, "/script-to-shotlist EXT. DINER - NIGHT\nMaya waits in the rain.")
        reply = next(p["text"] for p in asked["messages"][1]["parts"] if p["type"] == "text")
        assert reply.startswith("Following the Script to shot list skill")
        question = next(
            c for m in asked["messages"] for c in m["tool_calls"] if c["status"] == "question"
        )
        api.post(f"/api/director/sessions/{sid}/calls/{question['id']}/answer", json={"skip": True})
        done = settle(api, sid)
        assert done["status"] == "idle"
        assert "stops before generating" in done["messages"][-1]["parts"][0]["text"]
        made: list[Any] = [c["name"] for m in done["messages"] for c in m["tool_calls"]]
        assert "generate_image" not in made
