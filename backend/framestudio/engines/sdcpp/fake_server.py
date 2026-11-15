"""A stand-in for stable-diffusion.cpp's ``sd-server`` (decision D8): the
native model and job API it answers (``/sdcpp/v1/...``), no model weights.
The supervisor runs it in the offline demo and the tests, so the engine's
life cycle, model loading, progress, Cancel, release and out-of-memory advice
work anywhere.

- ``models/load`` checks that every selected file exists under the model root
  (as the real server rejects unknown files) and remembers the selection;
  ``models/unload`` forgets it and is counted.
- A job reports ``sampling`` progress per step
  (``FRAMESTUDIO_FAKE_SDCPP_STEP_SECONDS`` apart), then returns a PNG a
  quarter of the requested size with the prompt written on it.
- A prompt containing "force out of memory" fails with Vulkan's allocation
  error, one containing "force engine error" with an ordinary error.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import os
import time
import uuid
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from PIL import Image, ImageDraw

STEP = float(os.environ.get("FRAMESTUDIO_FAKE_SDCPP_STEP_SECONDS", "0.05"))


def _now() -> int:
    return int(time.time() * 1000)


def build(models: Path) -> FastAPI:
    app = FastAPI()
    state: dict[str, Any] = {
        "status": "empty",
        "recipe": None,
        "models": {},
        "unloads": 0,
        "loads": 0,
        "revision": 0,
    }
    jobs: dict[str, dict[str, Any]] = {}

    def status() -> dict[str, Any]:
        return {
            "state": state["status"],
            "recipe": state["recipe"],
            "models": state["models"],
            "error": None,
            "revision": state["revision"],
            "fake": {"loads": state["loads"], "unloads": state["unloads"]},
        }

    @app.get("/sdcpp/v1/models/status")
    async def models_status() -> dict[str, Any]:
        return status()

    @app.post("/sdcpp/v1/models/load")
    async def load(request: Request) -> Any:
        body = await request.json()
        if any(j["status"] in ("queued", "generating") for j in jobs.values()):
            return JSONResponse({"error": "busy", "code": "model_busy"}, status_code=409)
        selection = body.get("models") or {}
        for slot, file_id in selection.items():
            if file_id and not (models / file_id).is_file():
                return JSONResponse(
                    {
                        "error": f"unknown model file for {slot}: {file_id}",
                        "code": "invalid_model_config",
                    },
                    status_code=400,
                )
        state.update(status="ready", recipe=body.get("recipe"), models=selection)
        state["loads"] += 1
        state["revision"] += 1
        return status()

    @app.post("/sdcpp/v1/models/unload")
    async def unload() -> dict[str, Any]:
        state.update(status="empty", recipe=None, models={})
        state["unloads"] += 1
        state["revision"] += 1
        return status()

    async def execute(job: dict[str, Any], body: dict[str, Any]) -> None:
        job.update(status="generating", started=_now())
        prompt = str(body.get("prompt", ""))
        steps = int((body.get("sample_params") or {}).get("sample_steps") or 4)
        if "force out of memory" in prompt:
            job.update(
                status="failed",
                completed=_now(),
                error={
                    "code": "generation_failed",
                    "message": "ggml_vulkan: Device memory allocation of size 2147483648 failed. "
                    "ErrorOutOfDeviceMemory",
                },
            )
            return
        if "force engine error" in prompt:
            job.update(
                status="failed",
                completed=_now(),
                error={"code": "generation_failed", "message": "Error while sampling."},
            )
            return
        for step in range(1, steps + 1):
            await asyncio.sleep(STEP)
            if job.get("cancel"):
                job.update(
                    status="cancelled",
                    completed=_now(),
                    error={"code": "cancelled", "message": "job cancelled by client"},
                )
                return
            job["progress"] = {
                "stage": "sampling",
                "detail": "",
                "pass": 1,
                "completed": step,
                "total": steps,
                "unit": "steps",
            }
        width, height = int(body.get("width") or 512), int(body.get("height") or 512)
        image = Image.new("RGB", (max(8, width // 4), max(8, height // 4)), (150, 70, 40))
        ImageDraw.Draw(image).text((8, 8), f"fake sd.cpp: {prompt[:40]}", fill=(255, 255, 255))
        out = io.BytesIO()
        image.save(out, format="PNG")
        job.update(
            status="completed",
            completed=_now(),
            result={
                "output_format": "png",
                "images": [{"index": 0, "b64_json": base64.b64encode(out.getvalue()).decode()}],
            },
        )

    @app.post("/sdcpp/v1/img_gen")
    async def img_gen(request: Request) -> Any:
        if state["status"] != "ready":
            return JSONResponse(
                {"error": "No model is loaded", "code": "model_not_loaded"}, status_code=503
            )
        body = await request.json()
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        job: dict[str, Any] = {
            "id": job_id,
            "kind": "img_gen",
            "status": "queued",
            "created": _now(),
            "started": None,
            "completed": None,
            "queue_position": 0,
            "result": None,
            "error": None,
            "progress": {
                "stage": "queued",
                "detail": "",
                "pass": 0,
                "completed": None,
                "total": None,
                "unit": None,
            },
        }
        jobs[job_id] = job
        asyncio.get_running_loop().create_task(execute(job, body))
        return JSONResponse(
            {
                "id": job_id,
                "kind": "img_gen",
                "status": "queued",
                "created": job["created"],
                "poll_url": f"/sdcpp/v1/jobs/{job_id}",
            },
            status_code=202,
        )

    @app.get("/sdcpp/v1/jobs/{job_id}")
    async def get_job(job_id: str) -> Any:
        job = jobs.get(job_id)
        if job is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return {k: v for k, v in job.items() if k != "cancel"}

    @app.post("/sdcpp/v1/jobs/{job_id}/cancel")
    async def cancel(job_id: str) -> Any:
        job = jobs.get(job_id)
        if job is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        if job["status"] in ("queued", "generating"):
            job["cancel"] = True
            return {"id": job_id, "status": job["status"], "cancel_requested": True}
        return {k: v for k, v in job.items() if k != "cancel"}

    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-ip", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, default=1234)
    parser.add_argument("--model-dir", default="models")
    parser.add_argument("--backend", default=None)
    args, _unknown = parser.parse_known_args()
    print(f"fake sd-server: backend {args.backend or 'auto'}", flush=True)
    app = build(Path(args.model_dir))
    uvicorn.run(app, host=args.listen_ip, port=args.listen_port, log_level="warning")


if __name__ == "__main__":
    main()
