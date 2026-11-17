"""M6.2: the Director's loop on a scripted model, without network. Tool calls
run (reads together), spend waits for approval within the session budget,
questions wait for answers, cancelling and failing leave a valid
conversation, long sessions are compacted, and a session quit mid-turn or
mid-approval resumes cleanly in a new process."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.db.models import DirectorSession, DirectorToolCall
from framestudio.director import store
from framestudio.llm.base import ChatRequest, ImagePart, TextPart, ToolCall, ToolResult
from framestudio.llm.fake import FakeLLM, Turn
from framestudio.providers.base import ProviderError

from .conftest import AUTH, BASE_URL, TOKEN, wait_until
from .test_elements import upload
from .test_library import services_of

FAST = [{"name": "latency_seconds", "value": 0}]


def call(tool: str, /, **args: Any) -> ToolCall:
    return ToolCall("", tool, args)


def results(request: ChatRequest) -> dict[str, Any]:
    """The last tool results the model was given, by tool name."""
    names: dict[str, str] = {}
    for message in request.messages:
        for part in message.parts:
            if isinstance(part, ToolCall):
                names[part.id] = part.name
    out: dict[str, Any] = {}
    for part in request.messages[-1].parts:
        if isinstance(part, ToolResult):
            out[names[part.call_id]] = part.content if part.is_error else json.loads(part.content)
    return out


def client_for(root: Path, llm: FakeLLM, **director: Any) -> TestClient:
    config = Config(data_dir=root / "data", token=TOKEN, ui_dist=root / "ui")
    app = create_app(config, llms={"fake": llm})
    if director:
        for key, value in director.items():
            setattr(app.state.services.director, key, value)
    return TestClient(app, base_url=BASE_URL, headers=AUTH)


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM(default=None)


@pytest.fixture
def api(tmp_path: Path, llm: FakeLLM) -> Iterator[TestClient]:
    with client_for(tmp_path, llm) as client:
        yield client


def new_session(client: TestClient, **body: Any) -> dict[str, Any]:
    if "project_id" not in body:
        body["project_id"] = client.post("/api/projects", json={"name": "Night diner"}).json()["id"]
    response = client.post("/api/director/sessions", json=body)
    assert response.status_code == 201, response.text
    return response.json()  # type: ignore[no-any-return]


def settle(client: TestClient, session_id: str, timeout: float = 20) -> dict[str, Any]:
    """The session once its turn ended (idle, waiting or error)."""

    def done() -> dict[str, Any] | None:
        body = client.get(f"/api/director/sessions/{session_id}").json()
        return body if body["status"] != "running" else None

    return wait_until(done, timeout)  # type: ignore[no-any-return]


def say(client: TestClient, session_id: str, text: str, **extra: Any) -> dict[str, Any]:
    response = client.post(
        f"/api/director/sessions/{session_id}/messages", json={"text": text, **extra}
    )
    assert response.status_code == 200, response.text
    return settle(client, session_id)


def calls(session: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for m in session["messages"] for c in m["tool_calls"]]


def open_call(session: dict[str, Any], status: str) -> dict[str, Any]:
    (found,) = [c for c in calls(session) if c["status"] == status]
    return found


# ------------------------------------------------------------------ the loop


def test_a_scripted_session_runs_end_to_end(api: TestClient, llm: FakeLLM) -> None:
    session = new_session(api)
    sid, pid = session["id"], session["project_id"]
    api.post(f"/api/tools/update_brief?project_id={pid}", json={"text": "Rain on chrome."})

    def look_at_result(request: ChatRequest) -> Turn:
        state = results(request)["get_job"]
        return Turn(tool_calls=(call("view_image", asset_id=state["generations"][0]["asset_id"]),))

    def ask(request: ChatRequest) -> Turn:
        # The picture came with the result.
        assert any(isinstance(p, ImagePart) for p in request.messages[-1].parts)
        return Turn(
            "One question first.",
            tool_calls=(
                call(
                    "ask_user",
                    questions=[{"question": "Rain or snow?", "options": ["Rain", "Snow"]}],
                ),
            ),
        )

    def generate(request: ChatRequest) -> Turn:
        board = results(request)["write_shot_list"]
        assert board["scenes"][0]["shots"][0]["status"] == "planned"
        return Turn(
            tool_calls=(
                call("generate_image", prompt="the diner in rain", model="mock", params=FAST),
            )
        )

    def wait_for_it(request: ChatRequest) -> Turn:
        job = results(request)["generate_image"]["generations"][0]["job_id"]
        return Turn(tool_calls=(call("get_job", job_id=job, wait_seconds=20),))

    def wrap_up(request: ChatRequest) -> Turn:
        answer = results(request)["ask_user"]["answers"][0]
        return Turn(f"Going with {answer['choices'][0]}. Keyframe 1 is ready.")

    llm.queue(
        Turn("Reading the brief.", tool_calls=(call("read_brief"), call("list_elements"))),
        Turn(
            tool_calls=(
                call(
                    "write_shot_list",
                    scenes=[
                        {"title": "Arrival", "shots": [{"title": "Wide", "prompt": "the diner"}]}
                    ],
                ),
            )
        ),
        generate,
        wait_for_it,
        look_at_result,
        ask,
        wrap_up,
    )
    first = say(api, sid, "Plan scene one and make a first keyframe.")
    # The brief was read (reads ran), the shot list written, then it stopped at the spend.
    assert first["status"] == "waiting" and first["waiting"] == 1
    assert "Rain on chrome." in llm.requests[1].messages[-1].parts[0].content  # type: ignore[union-attr]
    approval = open_call(first, "approval")
    assert (
        approval["name"] == "generate_image"
        and approval["estimate"]["summary"] == "1 image on Mock engine"
    )
    assert approval["estimate"]["runtime"] == "local"
    approved = api.post(
        f"/api/director/sessions/{sid}/calls/{approval['id']}/approve", json={"approve": True}
    )
    assert approved.status_code == 200, approved.text
    second = settle(api, sid)
    assert second["status"] == "waiting"
    question = open_call(second, "question")
    answered = api.post(
        f"/api/director/sessions/{sid}/calls/{question['id']}/answer",
        json={"answers": [{"question": "Rain or snow?", "choices": ["Rain"]}]},
    )
    assert answered.status_code == 200
    done = settle(api, sid)
    assert done["status"] == "idle" and done["waiting"] == 0
    assert done["messages"][-1]["parts"][0]["text"] == "Going with Rain. Keyframe 1 is ready."
    assert done["title"] == "Plan scene one and make a first keyframe."
    statuses = [(c["name"], c["status"]) for c in calls(done)]
    assert statuses == [
        ("read_brief", "done"), ("list_elements", "done"), ("write_shot_list", "done"),
        ("generate_image", "done"), ("get_job", "done"), ("view_image", "done"),
        ("ask_user", "done"),
    ]  # fmt: skip
    # Every request was a valid conversation with the app's tools and the project.
    assert len(llm.requests) == 7
    first_request = llm.requests[0]
    assert "Night diner" in (first_request.system or "")
    assert {t.name for t in first_request.tools} >= {"generate_image", "ask_user"}
    kinds = [m["kind"] for m in done["messages"]]
    assert kinds[0] == "user" and kinds.count("results") == 6


def test_selected_assets_go_with_the_message(api: TestClient, llm: FakeLLM) -> None:
    session = new_session(api)
    picture = upload(api, (200, 50, 50), session["project_id"])
    llm.queue(Turn("A red square."))
    done = say(api, session["id"], "What is this?", asset_ids=[picture])
    assert done["messages"][0]["parts"][0] == {
        **done["messages"][0]["parts"][0],
        "type": "image",
        "asset_id": picture,
    }
    (request,) = llm.requests
    assert isinstance(request.messages[0].parts[0], ImagePart)
    assert isinstance(request.messages[0].parts[1], TextPart)
    # The project context lists the recent asset too.
    assert picture in (request.system or "")


def test_bad_calls_come_back_as_errors_the_model_can_fix(api: TestClient, llm: FakeLLM) -> None:
    session = new_session(api)

    def check(request: ChatRequest) -> Turn:
        got = results(request)
        assert got["no_such_tool"].startswith("not_found")
        assert "limit" in got["search_assets"]
        assert got["get_asset"].startswith("not_found")
        return Turn("Sorry, fixed.")

    llm.queue(
        Turn(
            tool_calls=(
                call("no_such_tool"),
                call("search_assets", limit=999),
                call("get_asset", asset_id="missing"),
            )
        ),
        check,
    )
    done = say(api, session["id"], "Find things.")
    assert done["status"] == "idle"
    assert [c["status"] for c in calls(done)] == ["error", "error", "error"]


def test_a_failing_model_marks_the_session_and_retry_runs_again(
    api: TestClient, llm: FakeLLM
) -> None:
    session = new_session(api)
    llm.queue(Turn(error=ProviderError("transient", "The model is overloaded.")), Turn("Back."))
    failed = say(api, session["id"], "Hello")
    assert failed["status"] == "error" and failed["error"] == "The model is overloaded."
    api.post(f"/api/director/sessions/{session['id']}/retry")
    done = settle(api, session["id"])
    assert done["status"] == "idle" and done["messages"][-1]["parts"][0]["text"] == "Back."


def test_no_model_connected(tmp_path: Path) -> None:
    config = Config(data_dir=tmp_path / "data", token=TOKEN, ui_dist=tmp_path / "ui")
    with TestClient(create_app(config), base_url=BASE_URL, headers=AUTH) as client:
        session = new_session(client)
        assert session["effective_model"] is None
        failed = say(client, session["id"], "Hello")
        assert failed["status"] == "error" and "No language model" in failed["error"]


def test_a_busy_session_refuses_a_second_message(tmp_path: Path) -> None:
    slow = FakeLLM(script=[Turn("x" * 400)], default=None, delay=0.05, chunk=4)
    with client_for(tmp_path, slow) as client:
        session = new_session(client)
        client.post(f"/api/director/sessions/{session['id']}/messages", json={"text": "Go"})
        again = client.post(f"/api/director/sessions/{session['id']}/messages", json={"text": "Go"})
        assert again.status_code == 409
        client.post(f"/api/director/sessions/{session['id']}/cancel")


# ------------------------------------------------------------------ budget


def test_spend_stays_within_the_session_budget(api: TestClient, llm: FakeLLM) -> None:
    session = new_session(api, budget_usd=0.025)
    sid = session["id"]
    cloud = {"prompt": "the diner", "model": "mock-cloud", "params": FAST}

    def over(request: ChatRequest) -> Turn:
        refused = results(request)["generate_image"]
        assert "Over the session budget" in refused and "$0.03" in refused
        return Turn(tool_calls=(call("generate_image", count=2, **cloud),))

    llm.queue(Turn(tool_calls=(call("generate_image", count=3, **cloud),)), over, Turn("Asked."))
    first = say(api, sid, "Make three.")
    # Three ($0.03) were refused without asking; two ($0.02) wait for approval.
    assert [c["status"] for c in calls(first)] == ["error", "approval"]
    pending = open_call(first, "approval")
    assert pending["estimate"]["cost_usd"] == pytest.approx(0.02)
    # The budget drops before the user approves: the approval is refused.
    api.patch(f"/api/director/sessions/{sid}", json={"budget_usd": 0.01})
    api.post(f"/api/director/sessions/{sid}/calls/{pending['id']}/approve", json={"approve": True})
    done = settle(api, sid)
    assert (
        calls(done)[1]["status"] == "error" and "Over the session budget" in calls(done)[1]["error"]
    )
    assert done["usage"]["generation_cost_usd"] == 0
    # Raised again: one at $0.01 is approved and counted.
    api.patch(f"/api/director/sessions/{sid}", json={"budget_usd": 0.025})
    llm.queue(Turn(tool_calls=(call("generate_image", count=1, **cloud),)), Turn("Made one."))
    asked = say(api, sid, "Just one then.")
    api.post(
        f"/api/director/sessions/{sid}/calls/{open_call(asked, 'approval')['id']}/approve",
        json={"approve": True},
    )
    done = settle(api, sid)
    assert done["usage"]["generation_cost_usd"] == pytest.approx(0.01)
    assert done["usage"]["remaining_usd"] == pytest.approx(0.015)


def test_auto_approve_runs_spend_that_fits(api: TestClient, llm: FakeLLM) -> None:
    session = new_session(api, auto_approve=True, budget_usd=0.015)
    cloud = {"prompt": "x", "model": "mock-cloud", "params": FAST}
    llm.queue(
        Turn(tool_calls=(call("generate_image", **cloud), call("generate_image", **cloud))),
        Turn("One made, one over budget."),
    )
    done = say(api, session["id"], "Two please.")
    assert done["status"] == "idle"
    assert [c["status"] for c in calls(done)] == ["done", "error"]
    assert done["usage"]["generation_cost_usd"] == pytest.approx(0.01)


def test_gpu_minutes_are_budgeted_too(api: TestClient, llm: FakeLLM) -> None:
    session = new_session(api, budget_gpu_minutes=0.1)
    slow = [{"name": "latency_seconds", "value": 10}]
    llm.queue(
        Turn(tool_calls=(call("generate_image", prompt="x", model="mock", params=slow),)),
        Turn("ok"),
    )
    done = say(api, session["id"], "Make one.")
    (refused,) = calls(done)
    assert refused["status"] == "error" and "GPU time" in refused["error"]
    assert refused["estimate"]["gpu_seconds"] == 10


def test_declining_tells_the_model(api: TestClient, llm: FakeLLM) -> None:
    session = new_session(api)

    def heard(request: ChatRequest) -> Turn:
        assert results(request)["generate_image"] == "The user declined this: too pricey"
        return Turn("Understood.")

    llm.queue(Turn(tool_calls=(call("generate_image", prompt="x", model="mock-cloud"),)), heard)
    asked = say(api, session["id"], "Make one.")
    pending = open_call(asked, "approval")["id"]
    api.post(
        f"/api/director/sessions/{session['id']}/calls/{pending}/approve",
        json={"approve": False, "note": "too pricey"},
    )
    assert settle(api, session["id"])["status"] == "idle"


# ------------------------------------------------------------------ cancel


def test_cancel_while_waiting_and_while_writing(tmp_path: Path) -> None:
    llm = FakeLLM(default=None, delay=0.05, chunk=2)
    with client_for(tmp_path, llm) as api:
        session = new_session(api)
        sid = session["id"]
        llm.queue(Turn(tool_calls=(call("generate_image", prompt="x", model="mock-cloud"),)))
        waiting = say(api, sid, "Make one.")
        assert waiting["status"] == "waiting"
        cancelled = api.post(f"/api/director/sessions/{sid}/cancel").json()
        assert cancelled["status"] == "idle"
        assert calls(cancelled)[0]["status"] == "denied"
        assert cancelled["messages"][-1]["kind"] == "results"
        # Mid-reply: the partial text is dropped and the conversation stays valid.
        llm.queue(Turn("a long answer " * 40), Turn("Short."))
        api.post(f"/api/director/sessions/{sid}/messages", json={"text": "Talk."})
        wait_until(lambda: len(llm.requests) == 2)
        time.sleep(0.2)
        assert api.post(f"/api/director/sessions/{sid}/cancel").json()["status"] == "idle"
        done = say(api, sid, "Again, briefly.")
        assert done["messages"][-1]["parts"][0]["text"] == "Short."
        roles = [m["role"] for m in done["messages"]]
        assert roles == ["user", "assistant", "user", "user", "user", "assistant"]


def test_a_new_message_declines_open_approvals(api: TestClient, llm: FakeLLM) -> None:
    session = new_session(api)
    llm.queue(Turn(tool_calls=(call("generate_image", prompt="x", model="mock-cloud"),)))
    say(api, session["id"], "Make one.")

    def moved_on(request: ChatRequest) -> Turn:
        assert results(request)["generate_image"] == "The user wrote a new message instead."
        assert request.messages[-1].text == "Actually, wait."
        return Turn("Waiting.")

    llm.queue(moved_on)
    assert say(api, session["id"], "Actually, wait.")["status"] == "idle"


# ------------------------------------------------------------------ restarts


def test_waiting_for_approval_survives_a_restart(tmp_path: Path) -> None:
    llm = FakeLLM(default=None)
    llm.queue(Turn(tool_calls=(call("generate_image", prompt="x", model="mock", params=FAST),)))
    with client_for(tmp_path, llm) as api:
        session = new_session(api)
        waiting = say(api, session["id"], "Make one.")
        pending = open_call(waiting, "approval")
    later = FakeLLM(default=None, script=[Turn("Made it.")])
    with client_for(tmp_path, later) as api:
        assert api.get(f"/api/director/sessions/{session['id']}").json()["status"] == "waiting"
        api.post(
            f"/api/director/sessions/{session['id']}/calls/{pending['id']}/approve",
            json={"approve": True},
        )
        done = settle(api, session["id"])
        assert done["status"] == "idle" and calls(done)[0]["status"] == "done"
        assert done["messages"][-1]["parts"][0]["text"] == "Made it."


def test_quitting_mid_turn_resumes_on_the_next_start(tmp_path: Path) -> None:
    slow = FakeLLM(script=[Turn("x" * 2000)], default=None, delay=0.05, chunk=4)
    with client_for(tmp_path, slow) as api:
        session = new_session(api)
        api.post(f"/api/director/sessions/{session['id']}/messages", json={"text": "Go"})
        wait_until(lambda: len(slow.requests) == 1)
    # Quit mid-reply: the session is still "running" and nothing half-written was kept.
    later = FakeLLM(default=None, script=[Turn(tool_calls=(call("list_elements"),)), Turn("Done.")])
    with client_for(tmp_path, later) as api:
        done = settle(api, session["id"])
        assert done["status"] == "idle"
        assert [m["kind"] for m in done["messages"]] == [
            "user",
            "assistant",
            "results",
            "assistant",
        ]
        assert done["messages"][-1]["parts"][0]["text"] == "Done."


def test_work_interrupted_by_a_restart_is_never_repeated(tmp_path: Path) -> None:
    llm = FakeLLM(default=None)
    with client_for(tmp_path, llm) as api:
        session = new_session(api, auto_approve=True)
        sid = session["id"]
        llm.queue(
            Turn(
                tool_calls=(
                    call("list_elements"),
                    call("create_folder", name="Takes"),
                    call("generate_image", prompt="x", model="mock", params=FAST),
                )
            ),
            Turn("ok"),
        )
        say(api, sid, "Go")
        services = services_of(api)
        # Make it look as if the app stopped while all three were running.
        with services.db.session() as db:
            row = db.get(DirectorSession, sid)
            assert row is not None
            row.status = "running"
            last = next(m for m in store.messages(db, sid) if m.role == "assistant")
            for message in store.messages(db, sid):
                if message.seq > last.seq:
                    db.delete(message)
            for item in store.calls_of(db, last.id):
                item.status = "running"
                item.result = None

    def check(request: ChatRequest) -> Turn:
        got = results(request)
        assert isinstance(got["list_elements"], dict)  # read again
        assert "may have been done" in got["create_folder"]
        assert "Generations may have started" in got["generate_image"]
        return Turn("Checked.")

    with client_for(tmp_path, FakeLLM(default=None, script=[check])) as api:
        done = settle(api, sid)
        assert done["status"] == "idle"
        with services_of(api).db.session() as db:
            statuses = sorted(c.status for c in db.query(DirectorToolCall).all())
        assert statuses == ["done", "error", "error"]


# ------------------------------------------------------------------ compaction


def test_long_sessions_are_compacted(tmp_path: Path) -> None:
    llm = FakeLLM(default=None)
    with client_for(tmp_path, llm, compact_at=3000, keep=1200) as api:
        session = new_session(api)
        sid = session["id"]
        for index in range(4):
            llm.queue(Turn(f"Answer {index}: " + "words " * 150))
            say(api, sid, f"Question {index}: " + "more " * 50)

        def summarize(request: ChatRequest) -> Turn:
            assert request.response_schema is not None
            assert "Question 0" in request.messages[0].text
            return Turn(json.dumps({"summary": "The user asked four questions about the diner."}))

        llm.queue(summarize, Turn("Fresh answer."))
        done = say(api, sid, "Question 4")
        assert done["summary"] == "The user asked four questions about the diner."
        assert any(m["kind"] == "notice" for m in done["messages"])
        last = llm.requests[-1]
        assert last.messages[0].text.startswith("Summary of the conversation so far:")
        sent = " ".join(m.text for m in last.messages)
        assert "Question 0" not in sent and "Question 4" in sent
        # The conversation kept for the model still starts with the user and alternates.
        assert last.messages[0].role == "user"


# ------------------------------------------------------------------ offline demo

SCRIPT = (
    "EXT. DINER - NIGHT\nRain hammers the neon sign. Maya pushes through the door. "
    "Lou looks up from the counter.\n\nINT. DINER - NIGHT\nMaya sits in the last booth. "
    "Lou pours coffee without asking."
)


def test_the_offline_director_follows_the_m6_demo(tmp_path: Path) -> None:
    """Without a key, the demo model reads, makes elements, writes the shot
    list, asks two questions and makes the keyframe the user approves."""
    from framestudio.llm.fake import demo

    with client_for(tmp_path, FakeLLM(default=demo)) as api:
        api.patch("/api/settings", json={"mock_latency_seconds": 0.05})
        session = new_session(api)
        sid, pid = session["id"], session["project_id"]
        assert "Paste a script" in say(api, sid, "hi")["messages"][-1]["parts"][0]["text"]
        asked = say(api, sid, SCRIPT)
        question = open_call(asked, "question")
        assert [q["question"] for q in question["arguments"]["questions"]] == [
            "Which look should the film have?",
            "How many keyframes per shot?",
        ]
        handles = [e["handle"] for e in api.get(f"/api/elements?project_id={pid}").json()]
        assert sorted(handles) == ["lou", "maya"]
        board = api.post(f"/api/tools/read_shot_list?project_id={pid}", json={}).json()
        assert [s["title"] for s in board["scenes"]] == ["Ext. Diner - Night", "Int. Diner - Night"]
        assert board["scenes"][0]["shots"][1]["prompt"] == "@maya pushes through the door"
        api.post(
            f"/api/director/sessions/{sid}/calls/{question['id']}/answer",
            json={
                "answers": [
                    {"question": "Which look should the film have?", "choices": ["Film noir"]},
                    {"question": "How many keyframes per shot?", "choices": ["2"]},
                ]
            },
        )
        waiting = settle(api, sid)
        approval = open_call(waiting, "approval")
        # Two keyframes for each of the five planned shots, priced before they start.
        assert approval["name"] == "make_keyframes" and approval["arguments"]["count"] == 2
        assert approval["estimate"]["summary"] == "10 keyframes for 5 shots"
        api.post(
            f"/api/director/sessions/{sid}/calls/{approval['id']}/approve", json={"approve": True}
        )
        done = settle(api, sid)
        assert done["status"] == "idle"
        assert done["messages"][-1]["parts"][0]["text"].startswith("Keyframe 1 is in the project")
        assert [c["name"] for c in calls(done)][-2:] == ["get_job", "view_image"]
        # Approve one keyframe per shot once they are in, then ask to animate.
        board = wait_until(lambda: ready_board(api, pid), 30)
        for scene in board["scenes"]:
            for shot in scene["shots"]:
                keyframe = shot["keyframes"][0]["asset"]["id"]
                api.post(f"/api/shots/{shot['id']}/approve", json={"asset_id": keyframe})
        asked = say(api, sid, "Animate the approved shots.")
        animate = open_call(asked, "approval")
        assert animate["name"] == "animate_shots"
        assert animate["estimate"]["summary"] == "5 clips for 5 shots"
        api.post(
            f"/api/director/sessions/{sid}/calls/{animate['id']}/approve", json={"approve": True}
        )
        done = settle(api, sid)
        assert "Clips for 5 shot(s) are on the way" in done["messages"][-1]["parts"][0]["text"]


def ready_board(api: TestClient, project_id: str) -> dict[str, Any] | None:
    board = api.get(f"/api/projects/{project_id}/storyboard").json()
    shots = [s for scene in board["scenes"] for s in scene["shots"]]
    return board if all(s["status"] == "choose" for s in shots) else None


def test_reasoning_summaries_are_kept_for_the_panel(api: TestClient, llm: FakeLLM) -> None:
    session = new_session(api)
    llm.queue(Turn("Here.", reasoning="The user wants a quick answer."))
    done = say(api, session["id"], "Hi there")
    parts = done["messages"][-1]["parts"]
    assert parts[0] == {**parts[0], "type": "reasoning", "text": "The user wants a quick answer."}
    assert llm.requests[0].reasoning_summary
    # Shown, never sent back as text.
    llm.queue(Turn("Again."))
    say(api, session["id"], "More")
    assert "quick answer" not in " ".join(m.text for m in llm.requests[1].messages)


def test_reasoning_text_reads_every_provider() -> None:
    from framestudio.llm.base import reasoning_text

    claude = {"anthropic": {"content": [{"type": "thinking", "thinking": "Claude thinks."}]}}
    openai = {"openai": {"output": [{"type": "reasoning", "summary": [{"text": "GPT thinks."}]}]}}
    gemini = {"google": {"content": {"parts": [{"thought": True, "text": "Gemini thinks."}]}}}
    assert reasoning_text(claude) == "Claude thinks."
    assert reasoning_text(openai) == "GPT thinks."
    assert reasoning_text(gemini) == "Gemini thinks."
    assert reasoning_text({"anthropic": {"content": [{"type": "text", "text": "no"}]}}) == ""
