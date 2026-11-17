"""M6.1: the tool registry. Every tool runs the same through REST and through
the registry the Director uses; schemas are snapshotted; permission classes
hold (read tools change nothing, only spend tools start work, callers get
only the classes they are allowed); calls in a project stay in it.

Rewrite the schema snapshot after a deliberate change with
``FRAMESTUDIO_UPDATE_GOLDEN=1 uv run pytest tests/test_tools.py`` and read the diff.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from framestudio.db.base import Base
from framestudio.db.models import Job, Shot
from framestudio.llm.adapt import strict_schema
from framestudio.llm.base import ChatRequest, Message, validate_request
from framestudio.llm.fake import sample_for_schema
from framestudio.tools import ToolContext, ToolError, llm_schema, registry

from .test_elements import project, upload
from .test_library import services_of

GOLDEN = Path(__file__).parent / "golden" / "tools" / "schemas.json"
UPDATE = os.environ.get("FRAMESTUDIO_UPDATE_GOLDEN") == "1"
FAST = [{"name": "latency_seconds", "value": 0}]


def call(client: TestClient, tool: str, project_id: str | None = None, /, **args: Any) -> Any:
    query = f"?project_id={project_id}" if project_id else ""
    response = client.post(f"/api/tools/{tool}{query}", json=args)
    assert response.status_code == 200, response.text
    return response.json()


def invoke(
    client: TestClient, tool: str, project_id: str | None = None, /, **args: Any
) -> dict[str, Any]:
    """The same call through the registry, as the Director makes it."""
    ctx = ToolContext(services_of(client), project_id=project_id, caller="director")
    return asyncio.run(registry().invoke(ctx, tool, args)).result


@pytest.fixture
def world(authed: TestClient) -> dict[str, str]:
    """A project with a picture, a folder and an element; another project; a
    global picture."""
    pid = project(authed, "Night diner")
    other = project(authed, "Elsewhere")
    picture = upload(authed, (200, 40, 40), pid)
    global_picture = upload(authed, (40, 40, 200))
    hidden = upload(authed, (40, 200, 40), other)
    folder = authed.post("/api/folders", json={"name": "Keyframes", "project_id": pid}).json()
    element = authed.post(
        "/api/elements",
        json={"name": "Maya", "category": "character", "project_id": pid, "asset_ids": [picture]},
    ).json()
    return {
        "project": pid,
        "other": other,
        "picture": picture,
        "global_picture": global_picture,
        "hidden": hidden,
        "folder": folder["id"],
        "element": element["id"],
    }


def finished(client: TestClient, job_id: str, project_id: str) -> dict[str, Any]:
    state = call(client, "get_job", project_id, job_id=job_id, wait_seconds=20)
    assert state["finished"], state
    return state  # type: ignore[no-any-return]


# ------------------------------------------------------------------ the list


def test_the_registry_has_the_planned_tools() -> None:
    planned = {
        "search_assets", "get_asset", "view_image", "list_elements", "create_element",
        "update_element", "create_folder", "move_assets", "read_brief", "update_brief",
        "compile_shot", "estimate_generation", "generate_image", "generate_video", "get_job",
        "write_shot_list", "ask_user",
    }  # fmt: skip
    names = set(registry().names())
    assert planned <= names
    assert names - planned == {
        "list_folders", "list_models", "cinema_options", "read_shot_list", "use_skill",
        "make_keyframes", "approve_keyframe", "animate_shots",
    }  # fmt: skip


def test_rest_lists_every_tool_with_its_class(authed: TestClient) -> None:
    listed = {t["name"]: t for t in authed.get("/api/tools").json()}
    assert set(listed) == set(registry().names())
    assert listed["generate_video"]["permission"] == "spend"
    assert listed["update_brief"]["permission"] == "write"
    assert listed["view_image"]["permission"] == "read"
    assert listed["ask_user"]["interactive"] is True
    assert listed["write_shot_list"]["needs_project"] is True


def test_schema_snapshot() -> None:
    current = {
        tool.name: {
            "permission": tool.permission,
            "description": tool.description,
            "input": llm_schema(tool.input),
            "output": llm_schema(tool.output),
        }
        for tool in registry()
    }
    if UPDATE or not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
    assert json.loads(GOLDEN.read_text()) == json.loads(json.dumps(current)), (
        "Tool schemas changed: rerun with FRAMESTUDIO_UPDATE_GOLDEN=1 and review the diff"
    )


def _walk(node: Any) -> Any:
    """Every schema node (a property map's keys are names, not keywords)."""
    if isinstance(node, dict):
        yield node
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                for prop in value.values():
                    yield from _walk(prop)
            else:
                yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


@pytest.mark.parametrize("name", registry().names())
def test_every_schema_suits_every_provider(name: str) -> None:
    """No references or keywords strict modes refuse; the strict forms are
    objects; a minimal call made from the schema is valid for the tool."""
    tool = registry().get(name)
    spec = tool.spec()
    for node in _walk(spec.input_schema):
        assert "$ref" not in node and "$defs" not in node
        assert not {"title", "default", "minLength", "maxLength"} & node.keys()
    for strict in (
        strict_schema(spec.input_schema),
        strict_schema(spec.input_schema, require_all=True),
    ):
        assert strict["type"] == "object"
    validate_request(ChatRequest(model="m", messages=(Message.user("hi"),), tools=(spec,)))
    tool.input.model_validate(sample_for_schema(spec.input_schema))


# ------------------------------------------------------------------ each tool, both ways


def test_read_tools_answer_the_same_through_rest_and_the_registry(
    authed: TestClient, world: dict[str, str]
) -> None:
    pid = world["project"]
    calls: list[tuple[str, dict[str, Any]]] = [
        ("search_assets", {}),
        ("search_assets", {"where": "global"}),
        ("get_asset", {"asset_id": world["picture"]}),
        ("view_image", {"asset_id": world["picture"]}),
        ("list_folders", {}),
        ("read_brief", {}),
        ("list_elements", {}),
        ("list_models", {"mode": "video"}),
        ("cinema_options", {}),
        ("compile_shot", {"prompt": "@maya at the counter", "model": "mock-cloud"}),
        ("estimate_generation", {"prompt": "a diner", "model": "mock-cloud", "count": 2}),
        ("read_shot_list", {}),
    ]
    for name, args in calls:
        assert call(authed, name, pid, **args) == invoke(authed, name, pid, **args), name


def test_search_and_get_asset(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    found = call(authed, "search_assets", pid)
    ids = {a["id"] for a in found["items"]}
    # This project's and the global library's, never another project's.
    assert ids == {world["picture"], world["global_picture"]}
    assert {a["id"] for a in call(authed, "search_assets", pid, where="project")["items"]} == {
        world["picture"]
    }
    authed.patch(f"/api/assets/{world['picture']}", json={"caption": "a red booth"})
    assert [a["id"] for a in call(authed, "search_assets", pid, query="booth")["items"]] == [
        world["picture"]
    ]
    detail = call(authed, "get_asset", pid, asset_id=world["picture"])
    assert detail["caption"] == "a red booth" and detail["made_with"] is None
    # Outside the project, everything is visible.
    assert call(authed, "search_assets")["total"] == 3


def test_view_image_attaches_the_picture(authed: TestClient, world: dict[str, str]) -> None:
    ctx = ToolContext(services_of(authed), project_id=world["project"], caller="director")
    outcome = asyncio.run(registry().invoke(ctx, "view_image", {"asset_id": world["picture"]}))
    assert outcome.result["shown"] == "image"
    (image,) = outcome.images
    assert image.mime == "image/jpeg" and image.data[:2] == b"\xff\xd8"
    # REST gives the facts and where to see it, not the bytes.
    assert call(authed, "view_image", world["project"], asset_id=world["picture"])[
        "preview_url"
    ].startswith("/api/assets/")


def test_folders_and_moving(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    made = call(authed, "create_folder", pid, name="Takes", color="teal")
    assert made["project_id"] == pid and made["color"] == "teal"
    assert call(authed, "move_assets", pid, asset_ids=[world["picture"]], folder_id=made["id"]) == {
        "moved": 1
    }
    names = {f["name"]: f["asset_count"] for f in call(authed, "list_folders", pid)["folders"]}
    assert names == {"Keyframes": 0, "Takes": 1}
    # A global picture moves into the project; another project's cannot be touched.
    call(authed, "move_assets", pid, asset_ids=[world["global_picture"]])
    assert authed.get(f"/api/assets/{world['global_picture']}").json()["project_id"] == pid
    response = authed.post(
        f"/api/tools/move_assets?project_id={pid}", json={"asset_ids": [world["hidden"]]}
    )
    assert response.status_code == 404
    other_folder = authed.post(
        "/api/folders", json={"name": "Theirs", "project_id": world["other"]}
    ).json()
    response = authed.post(
        f"/api/tools/move_assets?project_id={pid}",
        json={"asset_ids": [world["picture"]], "folder_id": other_folder["id"]},
    )
    assert response.status_code == 404


def test_the_brief(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    call(authed, "update_brief", pid, text="# Night diner\n\nA short film.", mode="replace")
    out = call(authed, "update_brief", pid, text="Rain all night.")
    assert out["brief"] == "# Night diner\n\nA short film.\n\nRain all night."
    assert authed.get(f"/api/projects/{pid}").json()["brief"] == out["brief"]
    # Without a project the brief tools refuse.
    response = authed.post("/api/tools/read_brief", json={})
    assert (
        response.status_code == 422 and "inside a project" in response.json()["detail"]["message"]
    )


def test_elements(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    listed = call(authed, "list_elements", pid)["elements"]
    assert [(e["handle"], e["pictures"]) for e in listed] == [("maya", [world["picture"]])]
    made = call(
        authed,
        "create_element",
        pid,
        name="The Diner",
        category="location",
        description="Chrome and red vinyl.",
        pictures=[world["global_picture"]],
        ready=True,
    )
    assert made["handle"] == "the-diner" and made["status"] == "ready"
    assert made["project_id"] == pid
    changed = call(
        authed,
        "update_element",
        pid,
        element="@maya",
        description="Tall, red coat.",
        add_pictures=[world["global_picture"]],
        primary_picture=world["global_picture"],
    )
    assert changed["pictures"] == [world["global_picture"], world["picture"]]
    assert changed["description"] == "Tall, red coat." and changed["version"] > 1
    removed = call(
        authed, "update_element", pid, element=changed["id"], remove_pictures=[world["picture"]]
    )
    assert removed["pictures"] == [world["global_picture"]]
    # Conflicts and unknown elements are errors the model can act on.
    response = authed.post(
        f"/api/tools/create_element?project_id={pid}",
        json={"name": "Maya two", "category": "character", "handle": "maya"},
    )
    assert response.status_code == 409 and response.json()["detail"]["code"] == "conflict"
    response = authed.post(
        f"/api/tools/update_element?project_id={pid}", json={"element": "@nobody", "ready": True}
    )
    assert response.status_code == 404
    # Pictures from another project cannot be used here.
    response = authed.post(
        f"/api/tools/create_element?project_id={pid}",
        json={"name": "Ghost", "category": "character", "pictures": [world["hidden"]]},
    )
    assert response.status_code == 404


def test_models_cinema_compile_and_estimate(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    models = {m["id"]: m for m in call(authed, "list_models", pid)["models"]}
    assert {"mock", "mock-cloud"} <= set(models)
    assert models["mock-cloud"]["usd_each"] == pytest.approx(0.01)
    assert {p["name"] for p in models["mock"]["params"]} >= {"aspect"}
    options = call(authed, "cinema_options", pid)
    assert options["moves"] and options["genres"]
    genre = options["genres"][0]["id"]
    compiled = call(
        authed,
        "compile_shot",
        pid,
        prompt="@maya at the counter",
        model="mock-cloud",
        shot={"film": {"genre": genre}},
    )
    assert compiled["prompt"].startswith("Maya (image 1)")
    assert compiled["pictures"] == [f"image 1: {world['picture']} (@maya)"]
    estimate = call(
        authed, "estimate_generation", pid, prompt="a diner", model="mock-cloud", count=3
    )
    assert estimate["ok"] and estimate["cost_usd"] == pytest.approx(0.03)
    assert estimate["runtime"] == "api" and estimate["summary"] == "3 images on Mock cloud"
    refused = call(
        authed, "estimate_generation", pid, prompt="x", model="mock", count=4, aspect="7:3"
    )
    assert not refused["ok"] and refused["problems"]


def test_generate_and_follow_the_job(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    queued = call(
        authed, "generate_image", pid, prompt="@maya in the booth", model="mock", count=2,
        folder_id=world["folder"], params=FAST,
    )  # fmt: skip
    assert queued["model"] == "mock" and len(queued["generations"]) == 2
    for started in queued["generations"]:
        state = finished(authed, started["job_id"], pid)
        (generation,) = state["generations"]
        assert generation["status"] == "succeeded" and generation["asset_id"]
        asset = authed.get(f"/api/assets/{generation['asset_id']}").json()
        assert asset["project_id"] == pid and asset["folder_id"] == world["folder"]
    # Video from a start frame, through the registry this time.
    clip = invoke(
        authed, "generate_video", pid, prompt="she turns #dolly-in", model="auto",
        start_frame=world["picture"], duration=2, params=FAST,
    )  # fmt: skip
    state = finished(authed, clip["generations"][0]["job_id"], pid)
    assert state["generations"][0]["status"] == "succeeded"
    by_generation = call(authed, "get_job", pid, generation_id=clip["generations"][0]["id"])
    assert by_generation["job_id"] == clip["generations"][0]["job_id"]
    # Refusals come back as invalid with the reasons.
    response = authed.post(
        f"/api/tools/generate_video?project_id={pid}",
        json={
            "prompt": "x",
            "model": "mock",
            "references": [world["picture"]],
            "start_frame": world["picture"],
        },
    )
    assert response.status_code == 422
    assert "not both" in json.dumps(response.json()["detail"])


def test_spend_estimates_and_the_spending_cap(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    args = {"prompt": "a diner", "model": "mock-cloud", "count": 2}
    estimate = authed.post(f"/api/tools/generate_image/estimate?project_id={pid}", json=args).json()
    assert estimate["ok"] and estimate["cost_usd"] == pytest.approx(0.02)
    free = authed.post(f"/api/tools/create_folder/estimate?project_id={pid}", json={"name": "x"})
    assert free.json() == {**free.json(), "ok": True, "cost_usd": None}
    authed.put("/api/connections/mock-cloud", json={"monthly_cap_usd": 0.01})
    estimate = authed.post(f"/api/tools/generate_image/estimate?project_id={pid}", json=args).json()
    assert not estimate["ok"]
    response = authed.post(f"/api/tools/generate_image?project_id={pid}", json=args)
    assert response.status_code == 402 and response.json()["detail"]["code"] == "spend_cap"


def test_shot_list(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    shot_list = {
        "scenes": [
            {
                "title": "Arrival",
                "summary": "EXT. DINER - NIGHT",
                "shots": [
                    {"title": "Wide", "prompt": "the diner in rain #dolly-in", "duration": 30},
                    {
                        "title": "Maya",
                        "prompt": "@maya at the door, @stranger behind",
                        "notes": "She hesitates.",
                    },
                ],
            },
            {"title": "Inside", "shots": [{"title": "Booth", "prompt": "@maya sits"}]},
        ]
    }
    board = call(authed, "write_shot_list", pid, **shot_list)
    assert [s["title"] for s in board["scenes"]] == ["Arrival", "Inside"]
    wide, maya = board["scenes"][0]["shots"]
    assert wide["status"] == "planned" and wide["duration"] == 30
    assert maya["notes"] == "She hesitates."
    assert any("stranger" in w for w in board["warnings"])
    # The planned clip length is clamped to the video model's range.
    services = services_of(authed)
    with services.db.session() as session:
        row = session.get(Shot, wide["id"])
        assert row is not None and row.prompt_tokens[-1] == {"type": "move", "name": "dolly-in"}
        spec = services.catalog.get(row.video_model)
        assert spec is not None
        assert row.video_params["duration"] == spec.params["duration"].max
    # Keyframes for one shot; then a new list replaces the plan but keeps that work.
    made = authed.post(f"/api/shots/{maya['id']}/keyframes", json={"count": 1})
    assert made.status_code == 200, made.text
    replaced = call(
        authed, "write_shot_list", pid,
        scenes=[{"title": "Only", "shots": [{"title": "One", "prompt": "a cup of coffee"}]}],
    )  # fmt: skip
    assert [s["title"] for s in replaced["scenes"]] == ["Only"]
    assert [s["id"] for s in replaced["unplaced"]] == [maya["id"]]
    assert any("Kept 1 shot" in w for w in replaced["warnings"])
    with services.db.session() as session:
        assert session.get(Shot, wide["id"]) is None
    appended = call(
        authed, "write_shot_list", pid, mode="append",
        scenes=[{"title": "Coda", "shots": [{"title": "Two", "prompt": "an empty booth"}]}],
    )  # fmt: skip
    assert [s["title"] for s in appended["scenes"]] == ["Only", "Coda"]
    assert call(authed, "read_shot_list", pid)["scenes"] == appended["scenes"]
    # The shots API shows the new fields.
    shot = authed.get(f"/api/shots/{appended['scenes'][1]['shots'][0]['id']}").json()
    assert shot["status"] == "planned" and shot["scene_id"] == appended["scenes"][1]["id"]


# ------------------------------------------------------------------ permissions


def _snapshot(client: TestClient) -> dict[str, list[Any]]:
    services = services_of(client)
    out = {}
    with services.db.session() as session:
        for table in Base.metadata.sorted_tables:
            rows = session.execute(text(f"SELECT * FROM {table.name}")).all()  # noqa: S608
            out[table.name] = sorted(repr(tuple(r)) for r in rows)
    return out


def test_read_tools_change_nothing(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    queued = call(authed, "generate_image", pid, prompt="x", model="mock", params=FAST)
    job_id = queued["generations"][0]["job_id"]
    finished(authed, job_id, pid)
    before = _snapshot(authed)
    examples: dict[str, dict[str, Any]] = {
        "get_job": {"job_id": job_id},
        "use_skill": {"name": "trailer"},
        "get_asset": {"asset_id": world["picture"]},
        "view_image": {"asset_id": world["picture"]},
        "compile_shot": {"prompt": "@maya", "model": "mock-cloud"},
        "estimate_generation": {"prompt": "x", "model": "mock-cloud"},
    }
    read = [t for t in registry() if t.permission == "read" and not t.interactive]
    assert len(read) >= 11
    for tool in read:
        call(authed, tool.name, pid, **examples.get(tool.name, {}))
    assert _snapshot(authed) == before


def test_only_spend_tools_start_work(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    services = services_of(authed)

    def jobs() -> int:
        with services.db.session() as session:
            return len(session.scalars(select(Job.id)).all())

    examples: dict[str, dict[str, Any]] = {
        "create_folder": {"name": "New"},
        "move_assets": {"asset_ids": [world["picture"]]},
        "update_brief": {"text": "More."},
        "create_element": {"name": "Prop", "category": "prop"},
        "update_element": {"element": "@maya", "ready": True},
        "write_shot_list": {"scenes": [{"title": "S", "shots": [{"title": "T", "prompt": "p"}]}]},
    }
    writes = [t.name for t in registry() if t.permission == "write"]
    # approve_keyframe needs a keyframe: covered in tests/test_storyboard.py.
    writes.remove("approve_keyframe")
    assert sorted(writes) == sorted(examples)
    count = jobs()
    for name in writes:
        call(authed, name, pid, **examples[name])
    assert jobs() == count
    spends = [t for t in registry() if t.permission == "spend"]
    assert {t.name for t in spends} == {
        "generate_image", "generate_video", "make_keyframes", "animate_shots"
    }  # fmt: skip
    assert all(t.estimate is not None for t in spends)
    call(authed, "generate_image", pid, prompt="x", model="mock", params=FAST)
    assert jobs() == count + 1


def test_callers_get_only_their_classes(authed: TestClient, world: dict[str, str]) -> None:
    services = services_of(authed)
    pid = world["project"]
    reader = ToolContext(services, project_id=pid, caller="mcp", allowed=frozenset({"read"}))
    director = ToolContext(
        services, project_id=pid, caller="director", allowed=frozenset({"read", "write"})
    )

    async def run(ctx: ToolContext, name: str, args: dict[str, Any]) -> Any:
        return await registry().invoke(ctx, name, args)

    asyncio.run(run(reader, "list_elements", {}))
    for ctx, name, args in [
        (reader, "create_folder", {"name": "x"}),
        (reader, "generate_image", {"prompt": "x", "model": "mock"}),
        (director, "generate_video", {"prompt": "x", "model": "mock"}),
    ]:
        with pytest.raises(ToolError) as caught:
            asyncio.run(run(ctx, name, args))
        assert caught.value.kind == "forbidden"
    asyncio.run(run(director, "create_folder", {"name": "allowed"}))
    # The tools a model is offered follow the same classes.
    offered = {s.name for s in registry().specs(["read", "write"])}
    assert "generate_image" not in offered and "create_folder" in offered


def test_ask_user_needs_a_session(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    question = {"questions": [{"question": "Night or day?", "options": ["Night", "Day"]}]}
    response = authed.post(f"/api/tools/ask_user?project_id={pid}", json=question)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "needs_session"
    asked: list[Any] = []

    async def ask(questions: Any) -> dict[str, Any]:
        asked.append(questions)
        return {"answers": [{"question": "Night or day?", "choices": ["Night"]}]}

    ctx = ToolContext(services_of(authed), project_id=pid, caller="director", ask=ask)
    outcome = asyncio.run(registry().invoke(ctx, "ask_user", question))
    assert outcome.result["answers"][0]["choices"] == ["Night"]
    assert asked[0].questions[0].options == ["Night", "Day"]


def test_bad_arguments_and_unknown_tools(authed: TestClient, world: dict[str, str]) -> None:
    pid = world["project"]
    response = authed.post(
        f"/api/tools/search_assets?project_id={pid}", json={"limit": 999, "colour": 1}
    )
    assert response.status_code == 422
    problems = response.json()["detail"]["problems"]
    assert any(p.startswith("limit:") for p in problems) and any(
        p.startswith("colour:") for p in problems
    )
    assert authed.post("/api/tools/nope", json={}).status_code == 404
    assert authed.post("/api/tools/list_elements?project_id=missing", json={}).status_code == 404
    with pytest.raises(ToolError) as caught:
        asyncio.run(registry().invoke(ToolContext(services_of(authed)), "get_asset", {}))
    assert caught.value.kind == "invalid"
    assert "asset_id" in caught.value.as_text()
