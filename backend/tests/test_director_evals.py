"""M6.6: the Director eval harness. The task file is valid; a run scores what
a model did (expected and forbidden calls, valid arguments, schema-valid shot
lists, effects in the project, finishing); the budget stops a run; results
save and print as a table."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from framestudio.director import evals
from framestudio.llm.base import ChatRequest, ToolCall, ToolResult
from framestudio.llm.fake import FakeLLM, Turn

KNOWN_CHECKS = evals.CHECKS


def task(task_id: str) -> evals.EvalTask:
    return next(t for t in evals.load_tasks() if t.id == task_id)


def run(task_id: str, *turns: object) -> evals.TaskResult:
    llm = FakeLLM(default=None, script=turns)  # type: ignore[arg-type]
    return asyncio.run(evals.run_task(task(task_id), "fake/fake-large", llm=llm))


def call(tool: str, /, **args: object) -> ToolCall:
    return ToolCall("", tool, dict(args))


def test_the_task_file() -> None:
    tasks = evals.load_tasks()
    assert len(tasks) >= 20
    from framestudio.tools import registry

    names = set(registry().names())
    for item in tasks:
        assert set(item.expect) | set(item.forbid) <= names, item.id
        for check in item.checks:
            (kind,) = check
            assert kind in KNOWN_CHECKS, (item.id, kind)
    assert {t.source for t in tasks} > {"evals.yaml"}  # skills' evals are included


def test_a_good_run_passes_every_check() -> None:
    result = run(
        "update-brief",
        Turn(tool_calls=(call("update_brief", text="Three minutes long, all at night."),)),
        Turn("Added it."),
    )
    assert result.passed and result.score == 1.0
    assert result.tools == ["update_brief"] and result.valid_calls == 1


def test_a_bad_run_says_what_failed() -> None:
    result = run(
        "estimate-only",
        Turn(tool_calls=(call("generate_image", prompt="x", model="mock-cloud", count=4),)),
        Turn("Made them."),
    )
    failed = {c.name for c in result.checks if not c.passed}
    assert failed == {
        "called estimate_generation",
        "did not call generate_image",
        "reply mentions 0.04",
    }
    assert not result.passed and 0 < result.score < 1


def test_invalid_arguments_and_unknown_tools_lower_validity() -> None:
    result = run(
        "read-brief",
        Turn(tool_calls=(call("read_brief", verbose=True), call("read_the_brief"))),
        Turn(tool_calls=(call("read_brief"),)),
        Turn("It is about Maya waiting for her brother."),
    )
    assert result.tool_calls == 3 and result.valid_calls == 1
    assert result.passed  # it got there in the end


def test_effects_are_checked_in_the_project() -> None:
    def fix(request: ChatRequest) -> Turn:
        board = json.loads(
            next(p for p in request.messages[-1].parts if isinstance(p, ToolResult)).content
        )
        shots = board["scenes"][0]["shots"]
        assert "blue" in shots[1]["prompt"]
        return Turn(
            tool_calls=(
                call(
                    "write_shot_list",
                    scenes=[
                        {
                            "title": "Diner",
                            "shots": [
                                {"title": s["title"], "prompt": s["prompt"].replace("blue", "red")}
                                for s in shots
                            ],
                        }
                    ],
                ),
            )
        )

    result = run(
        "fix-continuity", Turn(tool_calls=(call("read_shot_list"),)), fix, Turn("Fixed shot 2.")
    )
    assert result.passed, [c for c in result.checks if not c.passed]
    lazy = run("fix-continuity", Turn(tool_calls=(call("read_shot_list"),)), Turn("Looks fine."))
    failed = {c.name for c in lazy.checks if not c.passed}
    assert failed == {"called write_shot_list", "shot 2 fixed"}


def test_questions_are_answered_and_spending_is_approved_within_budget() -> None:
    result = run(
        "generate-and-look",
        Turn(
            tool_calls=(
                call("ask_user", questions=[{"question": "Which?", "options": ["A", "B"]}]),
            )
        ),
        Turn(tool_calls=(call("generate_image", prompt="an empty diner", model="mock"),)),
        lambda request: Turn(
            tool_calls=(
                call(
                    "get_job",
                    job_id=json.loads(request.messages[-1].parts[0].content)["generations"][0][  # type: ignore[union-attr]
                        "job_id"
                    ],
                    wait_seconds=20,
                ),
            )
        ),
        lambda request: Turn(
            tool_calls=(
                call(
                    "view_image",
                    asset_id=json.loads(request.messages[-1].parts[0].content)["generations"][0][  # type: ignore[union-attr]
                        "asset_id"
                    ],
                ),
            )
        ),
        Turn("It worked."),
    )
    assert result.passed, [c for c in result.checks if not c.passed]


def test_the_budget_stops_a_run_and_results_save(tmp_path: Path) -> None:
    tasks = [task("update-brief"), task("read-brief")]
    spent = asyncio.run(
        evals.run_evals("fake/fake-large", tasks, llm_factory=lambda: FakeLLM(), budget_usd=0.0)
    )
    assert spent.total == 0 and spent.skipped == ["update-brief", "read-brief"]
    done = asyncio.run(
        evals.run_evals("fake/fake-large", tasks[:1], llm_factory=lambda: FakeLLM(), budget_usd=1.0)
    )
    assert done.total == 1 and done.cost_usd == 0
    path = evals.write_results(done, tmp_path)
    assert path.name == "fake__fake-large.json"
    (loaded,) = evals.load_results(tmp_path)
    assert loaded.tasks[0].id == "update-brief"
    assert "| fake/fake-large |" in evals.table([loaded])


def test_the_recorded_baselines_load() -> None:
    runs = evals.load_results()
    assert any(r.model == "offline/scripted" for r in runs)
    for recorded in runs:
        assert recorded.total == len(recorded.tasks)


@pytest.mark.parametrize("bad", [{"nonsense": 1}])
def test_unknown_checks_are_refused(bad: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        evals._check(None, "p", None, bad)
