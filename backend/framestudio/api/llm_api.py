"""Language models: what each connection offers and which one each task uses."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from framestudio.api.deps import ServicesDep
from framestudio.api.llm_errors import http_error
from framestudio.llm.local_check import LocalModels, ToolCheckJob, local_models
from framestudio.llm.prompt_help import EnhanceRequest, EnhanceResult, enhance_prompt
from framestudio.llm.registry import LLMOverview
from framestudio.providers.base import ProviderError

router = APIRouter(prefix="/api", tags=["llm"])


@router.get("/llm")
async def get_llm_overview(services: ServicesDep, refresh: bool = False) -> LLMOverview:
    """Models read from each connected provider's API (cached for ten minutes;
    ``refresh`` reads them again), and the model each task will use."""
    registry = services.llm_registry
    providers = await registry.models(refresh=refresh)
    return LLMOverview(providers=providers, tasks=registry.tasks())


@router.post("/llm/enhance")
async def enhance(body: EnhanceRequest, services: ServicesDep) -> EnhanceResult:
    """Rewrite a prompt with the model chosen for prompt help; the reply
    lists what changed so the composer can show a diff and undo it."""
    try:
        return await enhance_prompt(services, body)
    except ProviderError as exc:
        raise http_error(exc) from None


# ------------------------------------------------------------ this computer (M6.7)


@router.get("/llm/local")
async def get_local_models(services: ServicesDep) -> LocalModels:
    """Language models installed for llama.cpp, whether each passed the
    tool-call check, and where they run on this machine."""
    return await asyncio.to_thread(local_models, services)


class CheckStarted(BaseModel):
    job_id: str


@router.post("/llm/local/{model_id}/check", responses={404: {"description": "Not found"}})
async def check_local_model(model_id: str, services: ServicesDep) -> CheckStarted:
    """Run the tool-call check (50 turns) on a local model, as a job."""
    found = await asyncio.to_thread(local_models, services)
    model = next((m for m in found.models if m.model_id == model_id), None)
    if model is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That model is not installed for llama.cpp")
    payload = {"model_id": model_id, "name": model.name}
    job = await services.jobs.submit(
        ToolCheckJob.kind, payload, title=ToolCheckJob().title(payload)
    )
    return CheckStarted(job_id=job.id)
