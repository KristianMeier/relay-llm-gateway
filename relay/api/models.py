"""GET /v1/models: the aliases plus every "<provider>/<model>" in config."""

from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter()


def _entry(model_id: str, owned_by: str) -> dict:
    return {"id": model_id, "object": "model", "created": 0, "owned_by": owned_by}


@router.get("/v1/models")
async def list_models(request: Request):
    settings = request.app.state.gateway.settings
    data = [_entry(alias, "relay") for alias in settings.aliases]
    if settings.smart_routing:
        data.append(_entry(settings.smart_routing.alias, "relay"))
    for name, cfg in settings.providers.items():
        data += [_entry(f"{name}/{m}", name) for m in cfg.models]
    return {"object": "list", "data": data}


@router.get("/v1/models/{model_id:path}")
async def get_model(model_id: str, request: Request):
    from relay.errors import ModelNotFound

    settings = request.app.state.gateway.settings
    if not settings.resolve(model_id):
        raise ModelNotFound(f"The model '{model_id}' does not exist", code="model_not_found")
    return _entry(model_id, "relay" if model_id in settings.aliases else model_id.split("/")[0])
