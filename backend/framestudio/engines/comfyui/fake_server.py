"""A stand-in for ComfyUI (decision D8): the same HTTP and WebSocket API, no
PyTorch. The supervisor runs it in the offline demo and the tests
(``FRAMESTUDIO_FAKE_PROVIDERS=1``), so the engine's life cycle, progress,
Cancel, model reuse, release and out-of-memory advice work without a GPU.

- It logs Dynamic VRAM as on, or the legacy fallback with
  ``FRAMESTUDIO_FAKE_COMFY_LEGACY=1``.
- A run sends ``progress`` per sampler step (``FRAMESTUDIO_FAKE_COMFY_STEP_SECONDS``
  apart), writes a PNG to the output folder like ComfyUI's SaveImage (or, for
  SaveVideo, a test-pattern MP4 of the workflow's length and frame rate, with
  a tone when the video gets sound, made with ffmpeg), and reports the loader
  nodes as cached when the same model ran last.
- A prompt containing "force out of memory" fails with a CUDA out-of-memory
  error, one containing "force engine error" with an ordinary node error;
  ``/interrupt`` stops the run; ``/free`` unloads and is counted.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from PIL import Image, ImageDraw

from framestudio.providers.base import GenerationRequest
from framestudio.providers.mock import render_mp4

STEP = float(os.environ.get("FRAMESTUDIO_FAKE_COMFY_STEP_SECONDS", "0.05"))
LOADERS = {"UNETLoader", "UnetLoaderGGUF", "CLIPLoader", "VAELoader", "CheckpointLoaderSimple"}


def build(output: Path) -> FastAPI:
    app = FastAPI()
    sockets: dict[str, WebSocket] = {}
    history: dict[str, Any] = {}
    state: dict[str, Any] = {
        "loaded": None,
        "frees": 0,
        "interrupt": False,
        "counter": 0,
        "runs": 0,
    }
    queue: asyncio.Queue[tuple[str, str, dict[str, Any]]] = asyncio.Queue()

    async def send(client_id: str, kind: str, data: dict[str, Any]) -> None:
        ws = sockets.get(client_id)
        if ws is not None:
            await ws.send_json({"type": kind, "data": data})

    def save(prompt: dict[str, Any]) -> dict[str, Any]:
        prefix = "ComfyUI"
        width = height = 512
        text = ""
        length, fps, video, sound = 25, 24, False, False
        for node in prompt.values():
            inputs = node.get("inputs", {})
            kind = node.get("class_type")
            if kind in ("SaveImage", "SaveVideo"):
                prefix = inputs.get("filename_prefix", prefix)
                video = kind == "SaveVideo"
            if "width" in inputs and isinstance(inputs["width"], int):
                width, height = inputs["width"], inputs["height"]
            if isinstance(inputs.get("length"), int):
                length = inputs["length"]
            if kind == "CreateVideo" and isinstance(inputs.get("fps"), int | float):
                fps = inputs["fps"]
                sound = "audio" in inputs
            if kind == "CLIPTextEncode" and not text:
                text = str(inputs.get("text", ""))
        state["counter"] += 1
        folder = output / Path(prefix).parent
        folder.mkdir(parents=True, exist_ok=True)
        subfolder = str(Path(prefix).parent) if str(Path(prefix).parent) != "." else ""
        size = (width // 8 * 2, height // 8 * 2)  # a quarter, kept even for the encoder
        if video:
            name = f"{Path(prefix).name}_{state['counter']:05}_.mp4"
            request = GenerationRequest(mode="video", prompt=text, seed=state["counter"])
            render_mp4(request, str(folder / name), size, (length - 1) / fps, tone=sound)
            item = {"filename": name, "subfolder": subfolder, "type": "output"}
            return {"images": [item], "animated": [True]}
        name = f"{Path(prefix).name}_{state['counter']:05}_.png"
        image = Image.new("RGB", size, (40, 90, 160))
        ImageDraw.Draw(image).text((8, 8), f"fake comfy: {text[:40]}", fill=(255, 255, 255))
        image.save(folder / name)
        return {"images": [{"filename": name, "subfolder": subfolder, "type": "output"}]}

    async def execute(prompt_id: str, client_id: str, prompt: dict[str, Any]) -> None:
        state["interrupt"] = False  # an interrupt stops the current run only
        await send(client_id, "execution_start", {"prompt_id": prompt_id})
        model = next(
            (n["inputs"].get("unet_name") or n["inputs"].get("ckpt_name") for n in prompt.values()
             if n.get("class_type") in ("UNETLoader", "UnetLoaderGGUF", "CheckpointLoaderSimple")),
            None,
        )  # fmt: skip
        loaders = [k for k, n in prompt.items() if n.get("class_type") in LOADERS]
        if model is not None and model == state["loaded"]:
            await send(client_id, "execution_cached", {"nodes": loaders, "prompt_id": prompt_id})
        text = " ".join(
            str(n["inputs"].get("text", ""))
            for n in prompt.values()
            if n.get("class_type") == "CLIPTextEncode"
        )
        if "force out of memory" in text:
            await send(client_id, "execution_error", {
                "prompt_id": prompt_id, "node_id": "7", "node_type": "KSampler",
                "exception_type": "torch.OutOfMemoryError",
                "exception_message": "CUDA out of memory. Tried to allocate 2.00 GiB.",
            })  # fmt: skip
            return
        if "force engine error" in text:
            await send(client_id, "execution_error", {
                "prompt_id": prompt_id, "node_id": "3", "node_type": "CLIPTextEncode",
                "exception_type": "RuntimeError",
                "exception_message": "Error while encoding the prompt.",
            })  # fmt: skip
            return
        state["loaded"] = model
        sampler = next((k for k, n in prompt.items() if n.get("class_type") == "KSampler"), "1")
        steps = int(prompt.get(sampler, {}).get("inputs", {}).get("steps", 4))
        for step in range(1, steps + 1):
            await asyncio.sleep(STEP)
            if state["interrupt"]:
                state["interrupt"] = False
                await send(
                    client_id, "execution_interrupted", {"prompt_id": prompt_id, "node_id": sampler}
                )
                return
            await send(
                client_id,
                "progress",
                {"value": step, "max": steps, "prompt_id": prompt_id, "node": sampler},
            )
        saved = await asyncio.to_thread(save, prompt)
        state["runs"] += 1
        history[prompt_id] = {"outputs": {"10": saved}, "status": {"completed": True}}
        await send(client_id, "executing", {"node": None, "prompt_id": prompt_id})

    async def worker() -> None:
        while True:
            prompt_id, client_id, prompt = await queue.get()
            await execute(prompt_id, client_id, prompt)

    @app.on_event("startup")
    async def started() -> None:
        asyncio.get_running_loop().create_task(worker())

    @app.get("/system_stats")
    async def stats() -> dict[str, Any]:
        return {
            "system": {"comfyui_version": "0.45.0-fake", "python_version": sys.version.split()[0]},
            "devices": [{"name": "fake", "type": "cuda", "vram_total": 0, "vram_free": 0}],
            "fake": {"frees": state["frees"], "loaded": state["loaded"], "runs": state["runs"]},
        }

    @app.post("/prompt")
    async def prompt(body: dict[str, Any]) -> JSONResponse:
        workflow = body.get("prompt")
        if not isinstance(workflow, dict) or not workflow:
            return JSONResponse({"error": {"message": "Prompt has no outputs"}}, status_code=400)
        prompt_id = uuid.uuid4().hex
        await queue.put((prompt_id, body.get("client_id", ""), workflow))
        return JSONResponse({"prompt_id": prompt_id, "number": queue.qsize()})

    @app.get("/history/{prompt_id}")
    async def get_history(prompt_id: str) -> dict[str, Any]:
        return {prompt_id: history[prompt_id]} if prompt_id in history else {}

    @app.post("/interrupt")
    async def interrupt() -> dict[str, Any]:
        state["interrupt"] = True
        return {}

    @app.post("/free")
    async def free(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("unload_models"):
            state["loaded"] = None
            state["frees"] += 1
        return {}

    @app.websocket("/ws")
    async def ws(socket: WebSocket, clientId: str = "") -> None:
        await socket.accept()
        sockets[clientId] = socket
        await socket.send_json({"type": "status", "data": {"sid": clientId}})
        try:
            while True:
                await socket.receive_text()
        except WebSocketDisconnect:
            sockets.pop(clientId, None)

    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8188)
    parser.add_argument("--output-directory", default="output")
    args, _unknown = parser.parse_known_args()
    print("Total VRAM 0 MB, total RAM 0 MB (fake ComfyUI)", flush=True)
    if os.environ.get("FRAMESTUDIO_FAKE_COMFY_LEGACY") == "1":
        print(
            "No working comfy-aimdo install detected. DynamicVRAM support disabled. "
            "Falling back to legacy ModelPatcher. VRAM estimates may be unreliable",
            flush=True,
        )
    else:
        print("DynamicVRAM support detected and enabled", flush=True)
    app = build(Path(args.output_directory))
    uvicorn.run(app, host=args.listen, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
