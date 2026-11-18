"""Language models on this machine through llama.cpp (plan step M6.7).

Provider ``local``: the models of the local catalog that llama.cpp can run,
whose files are installed and which passed the tool-call check
(``director.toolcalls``). Requests go to ``llama-server``'s OpenAI-style chat
API on 127.0.0.1 (``engines.llamacpp``): the model's own chat template does
the tool calling (``--jinja``), pictures go as data URLs to its vision
projector, structured output as a JSON schema. Nothing leaves the machine and
nothing is billed; tokens are still counted in the usage ledger.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

import httpx2

from framestudio.llm.adapt import strict_schema
from framestudio.llm.base import (
    ChatRequest,
    ChatResponse,
    Done,
    ImagePart,
    Message,
    ModelInfo,
    StopReason,
    StreamEvent,
    TextDelta,
    TextPart,
    ToolCall,
    ToolCallEvent,
    ToolResult,
    Usage,
    collect,
    validate_request,
)
from framestudio.net import loopback_client
from framestudio.providers.base import ProviderError

if TYPE_CHECKING:
    from framestudio.engines.llamacpp.engine import LlamaEngine, LocalLLMChoice
    from framestudio.services import Services

PROVIDER = "local"
#: A reply on a CPU can take minutes (the first one reads ~9k tokens of tools).
TIMEOUT = 1800.0
_STOP: dict[str, StopReason] = {"stop": "end", "tool_calls": "tool_use", "length": "max_tokens"}


def chat_messages(request: ChatRequest) -> list[dict[str, Any]]:
    """The conversation in the OpenAI chat format llama-server takes."""
    out: list[dict[str, Any]] = []
    if request.system:
        out.append({"role": "system", "content": request.system})
    for message in request.messages:
        if message.role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": message.text or None}
            if message.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                    }
                    for c in message.tool_calls
                ]
            out.append(entry)
            continue
        content: list[dict[str, Any]] = []
        for part in message.parts:
            if isinstance(part, ToolResult):
                text = f"Error: {part.content}" if part.is_error else part.content
                out.append({"role": "tool", "tool_call_id": part.call_id, "content": text})
            elif isinstance(part, TextPart) and part.text:
                content.append({"type": "text", "text": part.text})
            elif isinstance(part, ImagePart):
                data = base64.standard_b64encode(part.data).decode()
                content.append(
                    {"type": "image_url", "image_url": {"url": f"data:{part.mime};base64,{data}"}}
                )
        if content:
            out.append({"role": "user", "content": content})
    return out


def chat_body(request: ChatRequest, stream: bool) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": request.model,
        "messages": chat_messages(request),
        "max_tokens": request.max_tokens,
        "stream": stream,
    }
    if stream:
        body["stream_options"] = {"include_usage": True}
    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                },
            }
            for t in request.tools
        ]
        body["parallel_tool_calls"] = True
    if request.response_schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "reply", "schema": strict_schema(request.response_schema)},
        }
    return body


def _arguments(text: str) -> dict[str, Any]:
    """A call's arguments; text that is not a JSON object stays visible as an
    argument the tool will refuse, so the model hears what went wrong."""
    try:
        value = json.loads(text or "{}")
    except json.JSONDecodeError:
        return {"unparsed_arguments": text[:2000]}
    return value if isinstance(value, dict) else {"unparsed_arguments": text[:2000]}


class LocalLLM:
    id = PROVIDER

    def __init__(self, services: Services, engine: LlamaEngine) -> None:
        self._services = services
        self.engine = engine

    # ------------------------------------------------------------ models

    def choices(self) -> list[LocalLLMChoice]:
        from framestudio.engines.llamacpp.engine import installed_llms

        if not self.engine.installed:
            return []
        return installed_llms(self._services)

    def offered(self) -> list[LocalLLMChoice]:
        """Installed models that passed the tool-call check."""
        from framestudio.director import toolcalls

        folder = self._services.paths.root / "director-checks"
        out = []
        for choice in self.choices():
            check = toolcalls.load(f"{PROVIDER}/{choice.model_id}", folder)
            if check is not None and check.passed:
                out.append(choice)
        return out

    def _info(self, choice: LocalLLMChoice) -> ModelInfo:
        return ModelInfo(
            id=choice.model_id,
            name=f"{choice.name} (this computer)",
            provider=PROVIDER,
            vision=choice.mmproj is not None,
            tools=True,
            structured_output=True,
            effort=False,
            context_tokens=16384,
            max_output_tokens=8192,
        )

    async def list_models(self) -> list[ModelInfo]:
        import asyncio

        return [self._info(c) for c in await asyncio.to_thread(self.offered)]

    def _find(self, model: str, checked: bool) -> LocalLLMChoice:
        pool = self.offered() if checked else self.choices()
        for choice in pool:
            if choice.model_id == model:
                return choice
        if any(c.model_id == model for c in self.choices()):
            raise ProviderError(
                "unavailable",
                f"{model} has not passed the tool-call check on this computer yet "
                "(Settings › Language models).",
                provider=PROVIDER,
                code="not_checked",
            )
        raise ProviderError(
            "not_found",
            f"{model} is not installed for llama.cpp (Settings › Models).",
            provider=PROVIDER,
        )

    # ------------------------------------------------------------ chat

    async def stream(
        self, request: ChatRequest, *, unchecked: bool = False
    ) -> AsyncIterator[StreamEvent]:
        """``unchecked`` lets the tool-call check itself talk to a model that
        has not passed it yet."""
        import asyncio

        validate_request(request, PROVIDER)
        choice = await asyncio.to_thread(self._find, request.model, not unchecked)
        text: list[str] = []
        reasoning: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        finish = "stop"
        usage = Usage()
        # On the GPU the reply holds the GPU lane until it ends (engine.serving).
        async with self.engine.serving(choice) as base:
            try:
                async with (
                    loopback_client(base, timeout=TIMEOUT) as client,
                    client.stream(
                        "POST", "/v1/chat/completions", json=chat_body(request, True)
                    ) as response,
                ):
                    if response.status_code != 200:
                        body = (await response.aread()).decode(errors="replace")[:500]
                        raise ProviderError(
                            "invalid_params" if response.status_code == 400 else "unknown",
                            f"llama.cpp answered {response.status_code}: {body}",
                            provider=PROVIDER,
                        )
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        chunk = json.loads(data)
                        if chunk.get("usage"):
                            used = chunk["usage"]
                            usage = Usage(
                                input_tokens=int(used.get("prompt_tokens") or 0),
                                output_tokens=int(used.get("completion_tokens") or 0),
                            )
                        for choice_delta in chunk.get("choices") or []:
                            delta = choice_delta.get("delta") or {}
                            if delta.get("content"):
                                text.append(delta["content"])
                                yield TextDelta(delta["content"])
                            if delta.get("reasoning_content"):
                                reasoning.append(delta["reasoning_content"])
                            for piece in delta.get("tool_calls") or []:
                                slot = calls.setdefault(
                                    int(piece.get("index", 0)), {"id": "", "name": "", "args": ""}
                                )
                                slot["id"] = piece.get("id") or slot["id"]
                                function = piece.get("function") or {}
                                slot["name"] += function.get("name") or ""
                                slot["args"] += function.get("arguments") or ""
                            if choice_delta.get("finish_reason"):
                                finish = choice_delta["finish_reason"]
            except httpx2.HTTPError as exc:
                raise ProviderError(
                    "transient", f"llama.cpp did not answer: {exc}", provider=PROVIDER
                ) from exc
        tool_calls = tuple(
            ToolCall(
                slot["id"] or f"call_{uuid.uuid4().hex[:12]}",
                slot["name"],
                _arguments(slot["args"]),
            )
            for _, slot in sorted(calls.items())
            if slot["name"]
        )
        for call in tool_calls:
            yield ToolCallEvent(call)
        native = {PROVIDER: {"reasoning": "".join(reasoning)}} if reasoning else {}
        message = Message("assistant", Message.assistant("".join(text), *tool_calls).parts, native)
        stop = _STOP.get(finish, "end")
        if tool_calls and stop == "end":
            stop = "tool_use"
        yield Done(ChatResponse(message, stop, usage, model=request.model, provider=PROVIDER))

    async def complete(self, request: ChatRequest, *, unchecked: bool = False) -> ChatResponse:
        return await collect(self.stream(request, unchecked=unchecked))
