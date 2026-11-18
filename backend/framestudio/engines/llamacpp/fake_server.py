"""A stand-in for llama.cpp's ``llama-server`` (decision D8): the OpenAI-style
chat API it answers (``/v1/chat/completions``, streamed or not, with tools
and images), ``/health`` and ``/v1/models``; no model weights.

It answers like the scripted offline Director (``llm.fake.demo``), and the
tool-call check's own fifty cases with the right tool and valid arguments, so
the offline Director, its check and its panel work anywhere.
``FRAMESTUDIO_FAKE_LLAMA_SLOPPY`` (0..1) makes that share of the check's
answers invalid, to stand in for a model that fails it;
``FRAMESTUDIO_FAKE_LLAMA_DELAY`` slows each streamed piece.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from framestudio.director import toolcalls as tc
from framestudio.llm.base import (
    ChatRequest,
    ImagePart,
    Message,
    Part,
    TextPart,
    ToolCall,
    ToolResult,
    ToolSpec,
)
from framestudio.llm.fake import Turn, demo

DELAY = float(os.environ.get("FRAMESTUDIO_FAKE_LLAMA_DELAY", "0"))
SLOPPY = float(os.environ.get("FRAMESTUDIO_FAKE_LLAMA_SLOPPY", "0"))

#: Valid arguments for each tool, as a model that understood would send them.
ANSWERS: dict[str, dict[str, Any]] = {
    "read_brief": {},
    "update_brief": {"text": "The film is shot entirely at night."},
    "list_elements": {},
    "create_element": {"name": "Ruth", "category": "character", "description": "Sixties."},
    "update_element": {"element": "@maya", "description": "Late twenties, green raincoat."},
    "search_assets": {"query": "diner"},
    "get_asset": {"asset_id": tc.ASSET},
    "view_image": {"asset_id": tc.ASSET},
    "list_folders": {},
    "create_folder": {"name": "Keyframes"},
    "move_assets": {"asset_ids": [tc.ASSET], "folder_id": tc.FOLDER},
    "list_models": {"mode": "video"},
    "cinema_options": {},
    "compile_shot": {"prompt": "@maya at the counter", "model": "mock-cloud"},
    "estimate_generation": {"prompt": "four stills", "model": "mock-cloud", "count": 4},
    "generate_image": {"prompt": "@maya behind the counter at 3 a.m."},
    "generate_video": {"prompt": "rain running down the diner window", "duration": 5},
    "get_job": {"job_id": tc.JOB, "wait_seconds": 60},
    "read_shot_list": {},
    "write_shot_list": {
        "scenes": [{"title": "Arrival", "shots": [{"title": "Wide", "prompt": "the diner"}]}]
    },
    "make_keyframes": {},
    "approve_keyframe": {"shot_id": tc.SHOT, "asset_id": tc.ASSET},
    "animate_shots": {},
    "use_skill": {"name": "trailer"},
    "ask_user": {"questions": [{"question": "Which look?", "options": ["Noir", "Warm 1970s"]}]},
}
_CASES = {case.prompt: (index, case) for index, case in enumerate(tc.CASES)}


def to_request(body: dict[str, Any]) -> ChatRequest:
    """The OpenAI-style request as the app's own, for the scripted answers."""
    system = None
    messages: list[Message] = []
    pending: list[Part] = []

    def flush() -> None:
        if pending:
            messages.append(Message("user", tuple(pending)))
            pending.clear()

    for item in body.get("messages", []):
        role, content = item.get("role"), item.get("content")
        if role == "system":
            system = content if isinstance(content, str) else ""
        elif role == "tool":
            text = content if isinstance(content, str) else json.dumps(content)
            pending.append(
                ToolResult(item.get("tool_call_id", ""), text, text.startswith("Error:"))
            )
        elif role == "user":
            parts: list[Part] = []
            for piece in content if isinstance(content, list) else [content or ""]:
                if isinstance(piece, str):
                    parts.append(TextPart(piece))
                elif piece.get("type") == "text":
                    parts.append(TextPart(piece.get("text", "")))
                elif piece.get("type") == "image_url":
                    url = piece["image_url"]["url"]
                    head, _, data = url.partition(",")
                    parts.append(ImagePart(base64.b64decode(data), head[5:].split(";")[0]))
            pending.extend(parts)
        elif role == "assistant":
            flush()
            calls = tuple(
                ToolCall(c["id"], c["function"]["name"], json.loads(c["function"]["arguments"]))
                for c in item.get("tool_calls") or []
            )
            messages.append(Message.assistant(item.get("content") or "", *calls))
    flush()
    tools = tuple(
        ToolSpec(
            t["function"]["name"], t["function"].get("description", ""), t["function"]["parameters"]
        )
        for t in body.get("tools") or []
    )
    schema = (body.get("response_format") or {}).get("json_schema", {}).get("schema")
    return ChatRequest(
        model=body.get("model", "local"),
        messages=tuple(messages) or (Message.user("hello"),),
        system=system,
        tools=tools,
        response_schema=schema,
        max_tokens=int(body.get("max_tokens") or 4096),
    )


def answer(request: ChatRequest) -> Turn:
    """The check's own cases get the right call; everything else, the demo."""
    users = [m for m in request.messages if m.role == "user"]
    if len(users) == 1 and request.tools:
        found = _CASES.get(users[0].text.strip())
        if found is not None:
            index, case = found
            name = case.expect[0]
            arguments = dict(ANSWERS[name])
            if SLOPPY and (index * 7919) % 100 < SLOPPY * 100:
                arguments["colour"] = "teal"  # not a field: the call is invalid
            return Turn(tool_calls=(ToolCall("", name, arguments),))
    return demo(request)


def _chunk(cid: str, model: str, delta: dict[str, Any], finish: str | None = None) -> str:
    payload = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload)}\n\n"


def build(alias: str) -> FastAPI:
    app = FastAPI()

    @app.get("/health")
    async def health() -> Any:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models() -> Any:
        return {"object": "list", "data": [{"id": alias, "object": "model"}]}

    @app.post("/v1/chat/completions")
    async def chat(raw: Request) -> Any:
        body = await raw.json()
        request = to_request(body)
        turn = answer(request)
        text = turn.text
        calls = [
            {
                "id": f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
            }
            for c in turn.tool_calls
        ]
        finish = "tool_calls" if calls else "stop"
        prompt_chars = sum(len(json.dumps(m)) for m in body.get("messages", []))
        usage = {
            "prompt_tokens": max(1, prompt_chars // 4),
            "completion_tokens": max(1, (len(text) + len(json.dumps(calls))) // 4),
        }
        cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        model = body.get("model") or alias
        if not body.get("stream"):
            message: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                message["tool_calls"] = calls
            if turn.reasoning:
                message["reasoning_content"] = turn.reasoning
            return JSONResponse(
                {
                    "id": cid,
                    "object": "chat.completion",
                    "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": usage,
                }
            )

        async def events() -> AsyncIterator[str]:
            yield _chunk(cid, model, {"role": "assistant", "content": None})
            if turn.reasoning:
                yield _chunk(cid, model, {"reasoning_content": turn.reasoning})
            for start in range(0, len(text), 12):
                if DELAY:
                    await asyncio.sleep(DELAY)
                yield _chunk(cid, model, {"content": text[start : start + 12]})
            for index, call in enumerate(calls):
                arguments = call["function"]["arguments"]
                yield _chunk(
                    cid,
                    model,
                    {
                        "tool_calls": [
                            {
                                "index": index,
                                "id": call["id"],
                                "type": "function",
                                "function": {"name": call["function"]["name"], "arguments": ""},
                            }
                        ]
                    },
                )
                half = len(arguments) // 2  # arguments arrive in pieces, as the real server's do
                for piece in (arguments[:half], arguments[half:]):
                    yield _chunk(
                        cid,
                        model,
                        {"tool_calls": [{"index": index, "function": {"arguments": piece}}]},
                    )
            final = json.loads(_chunk(cid, model, {}, finish)[6:])
            final["usage"] = usage
            yield f"data: {json.dumps(final)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("-m", dest="model", default="model.gguf")
    parser.add_argument("--alias", default="local")
    args, _unknown = parser.parse_known_args()
    print(f"fake llama-server: {args.alias} from {args.model}", flush=True)
    uvicorn.run(build(args.alias), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
