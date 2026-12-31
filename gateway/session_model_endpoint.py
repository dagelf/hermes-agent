"""Browse and register a user-selected OpenAI-compatible endpoint from a local session."""

import asyncio
import hashlib
import json
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from pydantic import ValidationError

from persistence.core.errors import AuthorityRefusal
from tui_gateway.contracts.canonical_projections import EndpointModel, ModelEndpointParams


def _normalize_endpoint(url: str) -> str:
    try:
        parsed = urlsplit(url.strip())
        valid = (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                 and not parsed.query and not parsed.fragment and not any(ch.isspace() for ch in url.strip()))
        # Accessing port also validates that it is numeric and in range.
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise AuthorityRefusal("invalid_params", field="base_url", detail="Use an HTTP(S) URL without credentials.")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/") or "/v1", "", ""))


async def _endpoint_json(url: str):
    try:
        async with asyncio.timeout(12), httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 2_000_000:
                        raise AuthorityRefusal("model_endpoint_failed", detail="The model catalog is too large.")
        return json.loads(body)
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError) as exc:
        raise AuthorityRefusal("model_endpoint_failed", detail="Could not read the endpoint's model catalog.") from exc


def _endpoint_model(row) -> EndpointModel:
    from agent.model_metadata import _extract_flat_context_length, _extract_first_int, _MAX_COMPLETION_KEYS

    parms = row.get("supported_parameters")
    return EndpointModel(
        id=row.get("id"), context_length=_extract_flat_context_length(row),
        max_completion_tokens=_extract_first_int(row, _MAX_COMPLETION_KEYS),
        supported_parameters=[p for p in parms if isinstance(p, str) and p.isascii() and p.isidentifier()][:100]
        if isinstance(parms, list) else [],
    )


async def _endpoint_catalog(base_url: str) -> list[dict]:
    payload = await _endpoint_json(base_url + "/models")
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise AuthorityRefusal("model_endpoint_failed", detail="Expected a model list in the response's data field.")
    models = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            entry = _endpoint_model(row)
        except ValidationError:
            continue
        models[entry.id] = entry.model_dump(exclude_none=True)
    return list(models.values())


async def _complete_model_metadata(base_url: str, model: EndpointModel) -> EndpointModel:
    if model.context_length and model.max_completion_tokens and model.supported_parameters:
        return model
    try:
        row = await _endpoint_json(f"{base_url}/models/{quote(model.id, safe='')}")
        if isinstance(row, dict) and row.get("id") == model.id:
            detail = _endpoint_model(row)
            return EndpointModel(
                id=model.id, context_length=model.context_length or detail.context_length,
                max_completion_tokens=model.max_completion_tokens or detail.max_completion_tokens,
                supported_parameters=model.supported_parameters or detail.supported_parameters,
            )
    except (AuthorityRefusal, ValidationError):
        pass  # The model-detail route is optional.
    return model


def _save_model(cfg, base_url, model):
    from hermes_cli.managed_scope import managed_config_keys

    key = "endpoint-" + hashlib.sha256(base_url.encode()).hexdigest()[:12]
    prefix = f"providers.{key}"
    written = ("providers", prefix, *(k for k in managed_config_keys() if k.startswith(prefix + ".")))
    providers = cfg.setdefault("providers", {})
    if not isinstance(providers, dict):
        raise AuthorityRefusal("invalid_params", field="providers", detail="Expected a provider mapping.")
    entry = providers.setdefault(key, {"name": base_url, "base_url": base_url, "api_mode": "chat_completions"})
    if not isinstance(entry, dict) or entry.get("base_url") != base_url:
        raise AuthorityRefusal("invalid_params", field=key, detail="The provider name is already in use.")
    entries = entry.setdefault("models", {})
    if not isinstance(entries, dict):
        raise AuthorityRefusal("invalid_params", field=key, detail="Expected a model mapping.")
    metadata = model.model_dump(exclude={"id"}, exclude_none=True)
    existing = entries.get(model.id)
    entries[model.id] = {**(existing if isinstance(existing, dict) else {}), **metadata}
    entry.setdefault("model", model.id)
    return {"base_url": base_url, "provider": f"custom:{key}"}, written


async def model_endpoint(connection, ref, params):
    from gateway.session_local import authorize_local_source
    from gateway.session_tui_config import _authorize_write, _write_profile_config

    if not connection.native_owner or not ref.session_id:
        raise AuthorityRefusal("permission_denied")
    _authorize_write(connection, ref, params)
    authority = connection.authority
    if authorize_local_source(authority.runner, authority.sessions[ref.session_id].source) is not True:
        raise AuthorityRefusal("permission_denied")
    try:
        request = ModelEndpointParams.model_validate(params)
    except ValidationError as exc:
        raise AuthorityRefusal("invalid_params") from exc
    base_url = _normalize_endpoint(request.base_url)
    if request.model is None:
        return {"base_url": base_url, "models": await _endpoint_catalog(base_url)}
    model = await _complete_model_metadata(base_url, request.model)
    return await asyncio.to_thread(_write_profile_config, connection,
                                   lambda cfg: _save_model(cfg, base_url, model))
