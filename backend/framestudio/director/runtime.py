"""The Director's loop (plan step M6.2).

A session is a conversation stored in the database; the loop is a function of
that state, so it can stop anywhere and pick up again:

* the last message is the user's (typed, or tool results): ask the model;
* the last message is the model's, with tool calls: settle each call (read
  tools run at once, several together; write tools in order; spend tools wait
  for the user's approval, or run at once with ``auto_approve`` while they fit
  the budget; ``ask_user`` waits for answers), then add the results;
* the last message is the model's, without calls: the turn is over.

When a call waits for the user the session is ``waiting`` and no task runs;
approving or answering starts the loop again. A running session survives a
restart: it is ``running`` in the database and resumes when the app starts.
Spend that was under way when the app stopped is never started twice: such a
call ends with an error telling the model to look before trying again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from sqlalchemy import select

from framestudio import prompts
from framestudio.db.base import utcnow
from framestudio.db.models import Asset, DirectorMessage, DirectorSession, DirectorToolCall
from framestudio.director import context, store
from framestudio.director.schemas import (
    WAITING,
    DirectorAnswers,
    DirectorApproval,
    DirectorMessageIn,
    DirectorSessionDetail,
)
from framestudio.director.skills import (
    ALWAYS,
    Skill,
    SkillSet,
    catalogue,
    instructions,
    load_skills,
)
from framestudio.llm.base import (
    ChatRequest,
    ChatResponse,
    Done,
    LLMProvider,
    Message,
    TextDelta,
    reasoning_text,
)
from framestudio.llm.metered import MeteredLLM
from framestudio.llm.pricing import price
from framestudio.providers.base import ProviderError
from framestudio.services import Services
from framestudio.tools import Registry, SpendEstimate, ToolContext, ToolError, registry
from framestudio.tools.story_tools import Answer, Answers, AskUser

log = logging.getLogger("framestudio.director")

MAX_TOKENS = 8192
#: Model turns in one go before the loop stops to let the user look.
MAX_STEPS = 40
#: Conversation size (characters) that triggers compaction, and how much of
#: the latest conversation is kept word for word.
COMPACT_AT = 400_000
KEEP_AFTER_COMPACT = 120_000


class DirectorBusy(Exception):
    """The session is in the middle of a turn (409)."""


class Director:
    def __init__(
        self,
        services: Services,
        tools: Registry | None = None,
        *,
        compact_at: int = COMPACT_AT,
        keep: int = KEEP_AFTER_COMPACT,
        max_steps: int = MAX_STEPS,
    ) -> None:
        self.services = services
        self.tools = tools or registry()
        self.compact_at = compact_at
        self.keep = keep
        self.max_steps = max_steps
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._stopping = False

    def skills(self) -> SkillSet:
        """Bundled and user skills (M6.4), read fresh so edits apply at once."""
        return load_skills(self.services.paths.skills, set(self.tools.names()))

    def active_skills(self, session: Any, session_id: str, skills: SkillSet) -> list[Skill]:
        """Skills named in the user's latest message, and those the Director
        chose with use_skill since."""
        rows = store.messages(session, session_id)
        start = max((i for i, m in enumerate(rows) if m.kind == "user"), default=None)
        if start is None:
            return []
        names = [p["name"] for p in rows[start].parts or [] if p.get("type") == "skill"]
        for row in rows[start + 1 :]:
            for call in store.calls_of(session, row.id) if row.role == "assistant" else []:
                if call.name == "use_skill" and call.status == "done" and call.result:
                    names.append(str(call.result.get("name")))
        found = [skills.get(n) for n in dict.fromkeys(names)]
        return [s for s in found if s is not None]

    @staticmethod
    def allowed_tools(active: list[Skill]) -> set[str] | None:
        """Tools the active skills allow (None: every tool)."""
        if not active or any(s.tools is None for s in active):
            return None
        return {t for s in active for t in s.tools or []} | set(ALWAYS)

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Resume sessions that were mid-turn when the app stopped."""
        ids = await asyncio.to_thread(self._recover)
        for session_id in ids:
            self._spawn(session_id)

    def _recover(self) -> list[str]:
        with self.services.db.session() as session:
            rows = session.scalars(
                select(DirectorSession).where(DirectorSession.status == "running")
            ).all()
            for row in rows:
                for call in store.open_calls(session, row.id):
                    if call.status != "running":
                        continue
                    if call.permission == "read":
                        call.status = "pending"  # looking again is harmless
                    else:
                        what = (
                            "Generations may have started: check with search_assets or "
                            "get_job before trying again."
                            if call.permission == "spend"
                            else "It may have been done: check before trying again."
                        )
                        store.finish_call(
                            call, "error", error=f"The app stopped while this ran. {what}"
                        )
            return [r.id for r in rows]

    async def stop(self) -> None:
        """Stop for shutdown: running sessions stay ``running`` and resume."""
        self._stopping = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks.clear()

    def running(self, session_id: str) -> bool:
        task = self._tasks.get(session_id)
        return task is not None and not task.done()

    async def idle(self, session_id: str) -> None:
        """Wait for the session's current turn to end (tests, evals)."""
        task = self._tasks.get(session_id)
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(task)

    # ------------------------------------------------------------ actions

    def _publish(self, row: DirectorSession) -> None:
        self.services.events.publish(
            "director.updated",
            {"id": row.id, "project_id": row.project_id, "status": row.status},
        )

    def _set_status(self, session_id: str, status: str, error: str | None = None) -> None:
        with self.services.db.session() as session:
            row = session.get(DirectorSession, session_id)
            if row is None:
                return
            row.status = status
            row.error = error
            row.updated_at = utcnow()
            session.flush()
            self._publish(row)

    async def send(self, session_id: str, body: DirectorMessageIn) -> DirectorSessionDetail:
        """Add the user's message and start a turn."""
        if self.running(session_id):
            raise DirectorBusy("The Director is still working on the last message.")

        def add() -> None:
            with self.services.db.session() as session:
                row = session.get(DirectorSession, session_id)
                if row is None:
                    raise LookupError("session")
                if row.status == "running":
                    raise DirectorBusy("The Director is still working on the last message.")
                for asset_id in body.asset_ids:
                    asset = session.get(Asset, asset_id)
                    if asset is None or asset.deleted_at is not None:
                        raise LookupError("asset")
                # Approvals and questions left open are declined: the user moved on.
                self._close_open(session, row, "The user wrote a new message instead.")
                parts: list[dict[str, Any]] = [
                    {"type": "image", "asset_id": a} for a in dict.fromkeys(body.asset_ids)
                ]
                known = self.skills().names()
                for token in prompts.parse(body.text, prompts.Vocabulary(skills=known)):
                    if isinstance(token, prompts.SkillToken):
                        parts.append({"type": "skill", "name": token.name})
                parts.append({"type": "text", "text": body.text})
                store.add_message(session, session_id, "user", "user", parts)
                if not row.title:
                    row.title = context._cut(" ".join(body.text.split()), 60)
                row.status = "running"
                row.error = None
                row.updated_at = utcnow()
                session.flush()
                self._publish(row)

        await asyncio.to_thread(add)
        self._spawn(session_id)
        return await asyncio.to_thread(store.get, self.services, session_id)

    def _close_open(self, session: Any, row: DirectorSession, reason: str) -> None:
        last = store.last_message(session, row.id)
        if last is None or last.role != "assistant":
            return
        calls = store.calls_of(session, last.id)
        if not calls:
            return
        for call in calls:
            if call.status in {"approval", "question", "approved", "pending", "running"}:
                status = "denied" if call.status == "approval" else "cancelled"
                store.finish_call(call, status, error=reason)
        session.flush()
        store.results_message(session, row.id, last)

    async def cancel(self, session_id: str) -> DirectorSessionDetail:
        """Stop the turn: open calls end as cancelled, the session goes idle.
        Generations already started keep running (cancel them in the app)."""
        task = self._tasks.pop(session_id, None)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

        def settle() -> None:
            with self.services.db.session() as session:
                row = session.get(DirectorSession, session_id)
                if row is None:
                    raise LookupError("session")
                self._close_open(session, row, "Cancelled by the user.")
                row.status = "idle"
                row.error = None
                row.updated_at = utcnow()
                session.flush()
                self._publish(row)

        await asyncio.to_thread(settle)
        return await asyncio.to_thread(store.get, self.services, session_id)

    async def retry(self, session_id: str) -> DirectorSessionDetail:
        """Run the turn again after the model failed."""
        if self.running(session_id):
            raise DirectorBusy("The Director is already working.")
        await asyncio.to_thread(self._set_status, session_id, "running")
        self._spawn(session_id)
        return await asyncio.to_thread(store.get, self.services, session_id)

    async def approve(
        self, session_id: str, call_id: str, body: DirectorApproval
    ) -> DirectorSessionDetail:
        def decide() -> bool:
            with self.services.db.session() as session:
                call = self._call(session, session_id, call_id, "approval")
                row = session.get(DirectorSession, session_id)
                assert row is not None
                if body.approve:
                    estimate = SpendEstimate.model_validate(call.estimate or {"ok": True})
                    problem = self._over_budget(session, row, estimate)
                    if problem:
                        store.finish_call(call, "error", error=problem)
                    else:
                        call.status = "approved"
                        self._count(call, estimate)
                else:
                    note = f": {body.note}" if body.note else "."
                    store.finish_call(call, "denied", error=f"The user declined this{note}")
                session.flush()
                return self._resume_if_settled(session, row)

        if await asyncio.to_thread(decide):
            self._spawn(session_id)
        return await asyncio.to_thread(store.get, self.services, session_id)

    async def answer(
        self, session_id: str, call_id: str, body: DirectorAnswers
    ) -> DirectorSessionDetail:
        def settle() -> bool:
            with self.services.db.session() as session:
                call = self._call(session, session_id, call_id, "question")
                asked = AskUser.model_validate(call.arguments)
                given = {a.question: a for a in body.answers}
                answers = [
                    Answer(question=q.question, skipped=True)
                    if body.skip or q.question not in given
                    else given[q.question]
                    for q in asked.questions
                ]
                store.finish_call(
                    call, "done", result=Answers(answers=answers).model_dump(mode="json")
                )
                row = session.get(DirectorSession, session_id)
                assert row is not None
                session.flush()
                return self._resume_if_settled(session, row)

        if await asyncio.to_thread(settle):
            self._spawn(session_id)
        return await asyncio.to_thread(store.get, self.services, session_id)

    def _call(self, session: Any, session_id: str, call_id: str, status: str) -> DirectorToolCall:
        call = session.get(DirectorToolCall, call_id)
        if call is None or call.session_id != session_id:
            raise LookupError("tool call")
        if call.status != status:
            raise DirectorBusy(f"That call is {call.status}, not waiting for this.")
        return call  # type: ignore[no-any-return]

    def _resume_if_settled(self, session: Any, row: DirectorSession) -> bool:
        if any(c.status in WAITING for c in store.open_calls(session, row.id)):
            self._publish(row)
            return False
        row.status = "running"
        row.updated_at = utcnow()
        session.flush()
        self._publish(row)
        return True

    # ------------------------------------------------------------ budget

    @staticmethod
    def _count(call: DirectorToolCall, estimate: SpendEstimate) -> None:
        call.cost_usd = estimate.cost_usd or 0.0
        call.gpu_seconds = estimate.gpu_seconds or 0.0

    def _over_budget(
        self, session: Any, row: DirectorSession, estimate: SpendEstimate
    ) -> str | None:
        used = store.usage(session, row)
        if (estimate.cost_usd or 0.0) > used.remaining_usd + 1e-9:
            return (
                f"Over the session budget: this costs about ${estimate.cost_usd:.2f} and "
                f"${max(used.remaining_usd, 0):.2f} is left. Ask the user to raise the budget."
            )
        minutes = (estimate.gpu_seconds or 0.0) / 60
        if minutes > used.remaining_gpu_minutes + 1e-9:
            return (
                f"Over the session's GPU time: this takes about {minutes:.1f} min and "
                f"{max(used.remaining_gpu_minutes, 0):.1f} min are left."
            )
        return None

    # ------------------------------------------------------------ the loop

    def _spawn(self, session_id: str) -> None:
        if self._stopping or self.running(session_id):
            return
        task = asyncio.create_task(self._run(session_id), name=f"director-{session_id}")
        self._tasks[session_id] = task
        task.add_done_callback(
            lambda t: (
                self._tasks.pop(session_id, None) if self._tasks.get(session_id) is t else None
            )
        )

    async def _run(self, session_id: str) -> None:
        try:
            for _ in range(self.max_steps):
                step = await asyncio.to_thread(self._next_step, session_id)
                if step == "model":
                    await self._model_turn(session_id)
                elif step == "calls":
                    if await self._settle_calls(session_id) == "waiting":
                        await asyncio.to_thread(self._set_status, session_id, "waiting")
                        return
                else:
                    await asyncio.to_thread(self._set_status, session_id, "idle")
                    return
            await asyncio.to_thread(
                self._set_status,
                session_id,
                "error",
                f"The Director took {self.max_steps} steps without finishing; "
                "say how to go on, or retry.",
            )
        except asyncio.CancelledError:
            raise
        except ProviderError as exc:
            log.warning("director session %s: %s", session_id, exc.message)
            await asyncio.to_thread(self._set_status, session_id, "error", exc.message)
        except Exception as exc:  # a bug: say so instead of hanging in "running"
            log.exception("director session %s failed", session_id)
            await asyncio.to_thread(
                self._set_status, session_id, "error", f"Something went wrong: {exc}"
            )

    def _next_step(self, session_id: str) -> str:
        with self.services.db.session() as session:
            last = store.last_message(session, session_id)
            if last is None:
                return "done"
            if last.role == "user":
                return "model"
            if any(p.get("type") == "tool_call" for p in last.parts or []):
                return "calls"
            return "done"

    # ------------------------------------------------------------ model

    def _llm(self, row: DirectorSession) -> tuple[LLMProvider, str]:
        if row.model:
            provider, _, model = row.model.partition("/")
            llm = self.services.llms.get(provider)
            if llm is None or not model:
                raise ProviderError(
                    "unavailable",
                    f"{row.model} is not connected. Pick another model or connect it.",
                    code="no_llm",
                )
            if isinstance(llm, MeteredLLM):
                llm = llm.for_source("director")
            return llm, model
        return self.services.llm_registry.for_task("director")

    def _request(self, session_id: str) -> tuple[ChatRequest, LLMProvider, str]:
        with self.services.db.session() as session:
            row = session.get(DirectorSession, session_id)
            if row is None:
                raise LookupError("session")
            llm, model = self._llm(row)
            rows = [
                m
                for m in store.messages(session, session_id)
                if m.kind != "notice" and m.seq > row.summary_seq
            ]
            messages = [store.to_message(self.services, session, m) for m in rows]
            if row.summary:
                messages.insert(
                    0, Message.user(f"Summary of the conversation so far:\n{row.summary}")
                )
            skills = self.skills()
            active = self.active_skills(session, session_id, skills)
            section = "\n\n".join(
                [catalogue(skills), *(instructions(skill) for skill in active)]
            ).strip()
            system = context.system_prompt(session, row.project_id, section)
        offered = self.tools.specs()
        allowed = self.allowed_tools(active)
        if allowed is not None:
            # Tools the conversation already used stay defined for the provider.
            used = {c.name for m in messages for c in m.tool_calls}
            offered = tuple(t for t in offered if t.name in allowed | used)
        request = ChatRequest(
            model=model,
            messages=tuple(store.merge_users(messages)),
            system=system,
            tools=offered,
            max_tokens=MAX_TOKENS,
            reasoning_summary=True,
        )
        return request, llm, model

    async def _model_turn(self, session_id: str) -> None:
        await self._maybe_compact(session_id)
        request, llm, _ = await asyncio.to_thread(self._request, session_id)
        response: ChatResponse | None = None
        async for event in llm.stream(request):
            if isinstance(event, TextDelta) and event.text:
                self.services.events.publish(
                    "director.delta", {"id": session_id, "text": event.text}
                )
            elif isinstance(event, Done):
                response = event.response
        if response is None:
            raise ProviderError("unknown", "The model stream ended without a reply.")
        await asyncio.to_thread(self._store_reply, session_id, response)

    def _store_reply(self, session_id: str, response: ChatResponse) -> None:
        rate = price(response.provider)
        cost = rate(response.model, response.usage) if response.provider else None
        with self.services.db.session() as session:
            parts = [store.part_json(p) for p in response.message.parts]
            thought = reasoning_text(response.message.native)
            if thought:  # shown folded in the panel; the native reply carries it back
                parts.insert(0, {"type": "reasoning", "text": thought})
            message = store.add_message(
                session,
                session_id,
                "assistant",
                "assistant",
                parts,
                native=dict(response.message.native),
                model=f"{response.provider}/{response.model}"
                if response.provider
                else response.model,
                stop_reason=response.stop_reason,
                usage=store.usage_of(response.usage),
                cost_usd=cost,
            )
            for position, call in enumerate(response.tool_calls):
                known = call.name in self.tools
                session.add(
                    DirectorToolCall(
                        session_id=session_id,
                        message_id=message.id,
                        call_id=call.id,
                        position=position,
                        name=call.name,
                        arguments=call.arguments,
                        permission=self.tools.get(call.name).permission if known else "read",
                        status="pending",
                    )
                )
            row = session.get(DirectorSession, session_id)
            assert row is not None
            row.updated_at = utcnow()
            session.flush()
            self._publish(row)

    # ------------------------------------------------------------ tools

    def _context(self, row: DirectorSession) -> ToolContext:
        return ToolContext(
            self.services, project_id=row.project_id, caller="director", session_id=row.id
        )

    def _open(
        self, session_id: str
    ) -> tuple[DirectorSession, list[tuple[str, str, str, dict[str, Any]]]]:
        with self.services.db.session() as session:
            row = session.get(DirectorSession, session_id)
            assert row is not None
            calls = [
                (c.id, c.name, c.status, dict(c.arguments or {}))
                for c in store.open_calls(session, session_id)
            ]
            session.expunge(row)
            return row, calls

    async def _plan_calls(self, session_id: str) -> tuple[list[str], list[str]]:
        """Decide each open call: (reads to run together, others to run in order).
        Spend calls are estimated and wait for approval unless auto-approved."""
        row, calls = await asyncio.to_thread(self._open, session_id)
        estimates: dict[str, SpendEstimate] = {}
        for call_id, name, status, arguments in calls:
            if status != "pending" or name not in self.tools:
                continue
            if self.tools.get(name).permission == "spend":
                estimates[call_id] = await self.tools.estimate(self._context(row), name, arguments)

        def decide() -> tuple[list[str], list[str]]:
            reads: list[str] = []
            ordered: list[str] = []
            skills = self.skills()
            with self.services.db.session() as session:
                current = session.get(DirectorSession, session_id)
                assert current is not None
                active = self.active_skills(session, session_id, skills)
                allowed = self.allowed_tools(active)
                for call in store.open_calls(session, session_id):
                    if (
                        allowed is not None
                        and call.name not in allowed
                        and call.status in {"pending", "running"}
                    ):
                        titles = ", ".join(s.title for s in active)
                        store.finish_call(
                            call,
                            "error",
                            error=f"forbidden: the active skill ({titles}) does not use "
                            f"{call.name}. Use the skill's tools, or ask the user.",
                        )
                        continue
                    if call.status == "approved":
                        ordered.append(call.id)
                        continue
                    if call.status not in {"pending", "running"}:
                        continue  # waiting for the user
                    try:
                        tool, _ = self.tools.parse(call.name, call.arguments)
                    except ToolError as exc:
                        store.finish_call(call, "error", error=exc.as_text())
                        continue
                    if tool.interactive:
                        call.status = "question"
                    elif tool.permission == "spend":
                        self._plan_spend(session, current, call, estimates[call.id])
                        if call.status == "approved":
                            ordered.append(call.id)
                    elif tool.permission == "read":
                        reads.append(call.id)
                    else:
                        ordered.append(call.id)
                session.flush()
            return reads, ordered

        return await asyncio.to_thread(decide)

    def _plan_spend(
        self, session: Any, row: DirectorSession, call: DirectorToolCall, estimate: SpendEstimate
    ) -> None:
        call.estimate = estimate.model_dump(mode="json")
        if not estimate.ok:
            store.finish_call(
                call,
                "error",
                error="It cannot run: " + "; ".join(estimate.problems or ["no reason given"]),
            )
            return
        problem = self._over_budget(session, row, estimate)
        if problem:
            store.finish_call(call, "error", error=problem)
        elif row.auto_approve:
            call.status = "approved"
            self._count(call, estimate)
        else:
            call.status = "approval"

    async def _settle_calls(self, session_id: str) -> str:
        """Run what can run; ``waiting`` when the user must approve or answer."""
        reads, ordered = await self._plan_calls(session_id)
        if reads:
            await asyncio.gather(*(self._run_call(session_id, c) for c in reads))
        for call_id in ordered:
            await self._run_call(session_id, call_id)

        def finish() -> str:
            with self.services.db.session() as session:
                calls = store.open_calls(session, session_id)
                if any(c.status in WAITING for c in calls):
                    row = session.get(DirectorSession, session_id)
                    assert row is not None
                    self._publish(row)
                    return "waiting"
                last = store.last_message(session, session_id)
                assert last is not None
                store.results_message(session, session_id, last)
                return "next"

        return await asyncio.to_thread(finish)

    async def _run_call(self, session_id: str, call_id: str) -> None:
        def begin() -> tuple[DirectorSession, str, dict[str, Any]]:
            with self.services.db.session() as session:
                call = session.get(DirectorToolCall, call_id)
                assert call is not None
                call.status = "running"
                row = session.get(DirectorSession, session_id)
                assert row is not None
                session.flush()
                session.expunge(row)
                self._publish(row)
                return row, call.name, dict(call.arguments or {})

        row, name, arguments = await asyncio.to_thread(begin)
        try:
            outcome = await self.tools.invoke(self._context(row), name, arguments)
        except ToolError as exc:
            await asyncio.to_thread(self._finish, call_id, "error", None, exc.as_text(), [])
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a bug in a tool: the model hears about it, the loop goes on
            log.exception("tool %s failed", name)
            await asyncio.to_thread(self._finish, call_id, "error", None, f"internal: {exc}", [])
            return
        await asyncio.to_thread(
            self._finish, call_id, "done", outcome.result, None, list(outcome.image_assets)
        )

    def _finish(
        self,
        call_id: str,
        status: str,
        result: dict[str, Any] | None,
        error: str | None,
        images: list[str],
    ) -> None:
        with self.services.db.session() as session:
            call = session.get(DirectorToolCall, call_id)
            if call is None:
                return
            store.finish_call(call, status, result=result, error=error, images=images)

    # ------------------------------------------------------------ compaction

    async def _maybe_compact(self, session_id: str) -> None:
        plan = await asyncio.to_thread(self._compaction_plan, session_id)
        if plan is None:
            return
        cut_seq, text, previous_summary = plan
        with self.services.db.session() as session:
            row = session.get(DirectorSession, session_id)
            assert row is not None
            llm, model = self._llm(row)
        request = ChatRequest(
            model=model,
            messages=(Message.user(text),),
            system=context.COMPACT_SYSTEM,
            response_schema=context.COMPACT_SCHEMA,
            max_tokens=4096,
        )
        response = await llm.complete(request)
        summary = str(response.parsed().get("summary") or "").strip() or previous_summary
        cost = (
            price(response.provider)(response.model, response.usage) if response.provider else None
        )

        def save() -> None:
            with self.services.db.session() as session:
                row = session.get(DirectorSession, session_id)
                assert row is not None
                row.summary = summary
                row.summary_seq = cut_seq
                # The summary's own tokens are part of the session's usage.
                store.add_message(
                    session,
                    session_id,
                    "assistant",
                    "notice",
                    [{"type": "text", "text": "Earlier messages were summarized to save room."}],
                    model=response.model,
                    usage=store.usage_of(response.usage),
                    cost_usd=cost,
                )

        await asyncio.to_thread(save)

    def _compaction_plan(self, session_id: str) -> tuple[int, str, str] | None:
        with self.services.db.session() as session:
            row = session.get(DirectorSession, session_id)
            assert row is not None
            rows: list[DirectorMessage] = [
                m
                for m in store.messages(session, session_id)
                if m.kind != "notice" and m.seq > row.summary_seq
            ]
            sizes = [context.size(store.to_message(self.services, session, m)) for m in rows]
            if sum(sizes) + len(row.summary) < self.compact_at:
                return None
            cut = context.cut_point(rows, sizes, self.keep)
            if cut is None or cut == 0:
                return None
            text = context.transcript(rows[:cut], row.summary)
            return rows[cut].seq - 1, text, row.summary
