"""M6.5: script to storyboard. The shot list schema; scenes and planned shots
over REST; batch keyframes for planned shots; approving and rejecting
keyframes; animating approved shots; editing and reordering; the same
actions as Director tools behind approval. A short script ends as a rough cut
of clips (and approved keyframes for shots not animated)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from framestudio.cinema.storyboard import PlannedShot, ShotList

from .conftest import wait_until
from .test_elements import project

LIST = {
    "scenes": [
        {
            "title": "Arrival",
            "summary": "EXT. DINER - NIGHT",
            "shots": [
                {"title": "Sign", "prompt": "rain on a neon diner sign", "duration": 3},
                {"title": "Door", "prompt": "a woman pushes through the diner door #dolly-in"},
            ],
        },
        {"title": "Booth", "shots": [{"title": "Coffee", "prompt": "coffee poured in a booth"}]},
    ]
}


@pytest.fixture
def fast(authed: TestClient) -> TestClient:
    authed.patch("/api/settings", json={"mock_latency_seconds": 0.02})
    return authed


def board(client: TestClient, pid: str) -> dict[str, Any]:
    response = client.get(f"/api/projects/{pid}/storyboard")
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def shots(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for scene in body["scenes"] for s in scene["shots"]]


def statuses(client: TestClient, pid: str) -> list[str]:
    return [s["status"] for s in shots(board(client, pid))]


def settled(client: TestClient, pid: str, status: str) -> dict[str, Any]:
    def check() -> dict[str, Any] | None:
        body = board(client, pid)
        return body if all(s["status"] == status for s in shots(body)) else None

    return wait_until(check, 20)  # type: ignore[no-any-return]


# ------------------------------------------------------------------ schema


def test_the_shot_list_schema() -> None:
    ShotList.model_validate(LIST)
    for bad in (
        {"scenes": []},
        {"scenes": [{"title": "Empty", "shots": []}]},
        {"scenes": [{"title": "X", "shots": [{"title": "T", "prompt": ""}]}]},
        {"scenes": [{"title": "X", "shots": [{"title": "T", "prompt": "p", "camera": "a"}]}]},
        {"scenes": [{"title": "X", "shots": [{"title": "T", "prompt": "p", "duration": 0}]}]},
        {"scenes": [{"title": "X", "shots": [{"title": "T", "prompt": "p"}] * 41}]},
    ):
        with pytest.raises(ValidationError):
            ShotList.model_validate(bad)
    shot = PlannedShot.model_validate(
        {"title": "T", "prompt": "p", "spec": {"film": {"genre": "noir"}, "moves": ["dolly-in"]}}
    )
    assert shot.spec is not None and shot.spec.moves == ["dolly-in"]


# ------------------------------------------------------------------ the flow


def test_a_script_becomes_a_rough_cut(fast: TestClient) -> None:
    pid = project(fast, "Diner")
    written = fast.put(f"/api/projects/{pid}/storyboard", json=LIST)
    assert written.status_code == 200, written.text
    assert statuses(fast, pid) == ["planned"] * 3
    first = shots(board(fast, pid))[0]
    assert first["duration"] == 3 and first["video_params"]["duration"] == 3

    # Keyframes for every planned shot, priced first.
    estimate = fast.post(f"/api/projects/{pid}/storyboard/keyframes/estimate", json={"count": 2})
    assert estimate.json()["summary"] == "6 keyframes for 3 shots" and estimate.json()["ok"]
    made = fast.post(f"/api/projects/{pid}/storyboard/keyframes", json={"count": 2}).json()
    assert len(made["shot_ids"]) == 3 and len(made["generations"]) == 6
    assert all(g["job_id"] for g in made["generations"])
    body = settled(fast, pid, "choose")
    # Planned shots are done: asking again makes nothing.
    again = fast.post(f"/api/projects/{pid}/storyboard/keyframes/estimate", json={}).json()
    assert not again["ok"] and again["summary"] == "Nothing to do"

    # Reject one keyframe (to the trash), approve one per shot.
    sign, door, coffee = shots(body)
    rejected = sign["keyframes"][1]["asset"]["id"]
    out = fast.post(f"/api/shots/{sign['id']}/reject", json={"asset_id": rejected}).json()
    assert [k["asset"]["id"] for k in out["keyframes"]] == [sign["keyframes"][0]["asset"]["id"]]
    assert fast.get(f"/api/assets/{rejected}").json()["deleted_at"] is not None
    for shot in (sign, door):
        keyframe = shot["keyframes"][0]["asset"]["id"]
        approved = fast.post(f"/api/shots/{shot['id']}/approve", json={"asset_id": keyframe})
        assert (
            approved.json()["status"] == "approved" and approved.json()["keyframe_id"] == keyframe
        )
    # Not another shot's picture.
    wrong = fast.post(f"/api/shots/{coffee['id']}/approve", json={"asset_id": rejected})
    assert wrong.status_code == 422
    assert statuses(fast, pid) == ["approved", "approved", "choose"]

    # Animate the approved shots (only those).
    estimate = fast.post(f"/api/projects/{pid}/storyboard/animate/estimate", json={}).json()
    assert estimate["ok"] and estimate["summary"] == "2 clips for 2 shots"
    named = fast.post(
        f"/api/projects/{pid}/storyboard/animate/estimate", json={"shot_ids": [coffee["id"]]}
    ).json()
    assert not named["ok"] and "approve a keyframe first" in named["problems"][0]
    started = fast.post(f"/api/projects/{pid}/storyboard/animate", json={}).json()
    assert started["shot_ids"] == [sign["id"], door["id"]]
    wait_until(lambda: statuses(fast, pid) == ["done", "done", "choose"], 30)
    body = board(fast, pid)
    clip = shots(body)[0]["clips"][0]
    assert clip["start_frame"] == sign["keyframes"][0]["asset"]["id"]
    assert clip["asset"]["kind"] == "video"


def test_editing_and_reordering(fast: TestClient) -> None:
    pid = project(fast, "Diner")
    fast.put(f"/api/projects/{pid}/storyboard", json=LIST)
    sign, door, coffee = shots(board(fast, pid))
    fast.post("/api/elements", json={"name": "Maya", "category": "character", "project_id": pid})
    edited = fast.patch(
        f"/api/shots/{door['id']}",
        json={"prompt": "@maya at the door", "notes": "She hesitates.", "duration": 99},
    )
    assert edited.status_code == 422  # duration is 1..30
    edited = fast.patch(
        f"/api/shots/{door['id']}",
        json={"prompt": "@maya at the door", "notes": "She hesitates.", "duration": 6},
    ).json()
    assert (
        edited["prompt_tokens"][0]["type"] == "element" and edited["prompt_tokens"][0]["element_id"]
    )
    assert edited["notes"] == "She hesitates." and edited["video_params"]["duration"] == 6
    first, second = board(fast, pid)["scenes"]
    # The booth scene first, and the door shot moves into it.
    order = {
        "scenes": [
            {"id": second["id"], "shot_ids": [coffee["id"], door["id"]]},
            {"id": first["id"], "shot_ids": [sign["id"]]},
        ]
    }
    body = fast.post(f"/api/projects/{pid}/storyboard/order", json=order).json()
    assert [s["title"] for s in body["scenes"]] == ["Booth", "Arrival"]
    assert [x["title"] for x in body["scenes"][0]["shots"]] == ["Coffee", "Door"]
    assert (
        fast.post(
            f"/api/projects/{pid}/storyboard/order",
            json={"scenes": [{"id": "nope", "shot_ids": []}]},
        ).status_code
        == 404
    )


def test_the_director_tools_need_approval_and_work_by_shot(fast: TestClient) -> None:
    pid = project(fast, "Diner")
    fast.put(f"/api/projects/{pid}/storyboard", json=LIST)
    listed = {t["name"]: t for t in fast.get("/api/tools").json()}
    assert listed["make_keyframes"]["permission"] == "spend"
    assert listed["animate_shots"]["permission"] == "spend"
    assert listed["approve_keyframe"]["permission"] == "write"
    sign = shots(board(fast, pid))[0]
    estimate = fast.post(
        f"/api/tools/make_keyframes/estimate?project_id={pid}", json={"shot_ids": [sign["id"]]}
    ).json()
    assert estimate["ok"] and estimate["summary"] == "1 keyframe for 1 shot"
    made = fast.post(
        f"/api/tools/make_keyframes?project_id={pid}", json={"shot_ids": [sign["id"]]}
    ).json()
    assert made["shot_ids"] == [sign["id"]] and made["generations"][0]["shot_id"] == sign["id"]

    def first_keyframe() -> str | None:
        shot = shots(board(fast, pid))[0]
        return shot["keyframes"][0]["asset"]["id"] if shot["status"] == "choose" else None

    keyframe = wait_until(first_keyframe, 20)
    approved = fast.post(
        f"/api/tools/approve_keyframe?project_id={pid}",
        json={"shot_id": sign["id"], "asset_id": keyframe},
    ).json()
    assert approved["approved_keyframe"] == keyframe and approved["status"] == "approved"
    animated = fast.post(f"/api/tools/animate_shots?project_id={pid}", json={}).json()
    assert animated["shot_ids"] == [sign["id"]]
    # Another project's shot cannot be approved from here.
    other = project(fast, "Other")
    response = fast.post(
        f"/api/tools/approve_keyframe?project_id={other}",
        json={"shot_id": sign["id"], "asset_id": keyframe},
    )
    assert response.status_code == 404
