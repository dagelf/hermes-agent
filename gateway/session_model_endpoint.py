"""Browse and register a user-selected OpenAI-compatible endpoint from a local session."""

import asyncio
import hashlib
import json
from pathlib import Path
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


async def _endpoint_json(url: str, headers: dict):
    try:
        async with asyncio.timeout(12), httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url, headers=headers) as response:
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


async def _endpoint_catalog(base_url: str, headers: dict) -> list[dict]:
    payload = await _endpoint_json(base_url + "/models", headers)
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


async def _complete_model_metadata(base_url: str, model: EndpointModel, headers: dict) -> EndpointModel:
    if model.context_length and model.max_completion_tokens and model.supported_parameters:
        return model
    try:
        row = await _endpoint_json(f"{base_url}/models/{quote(model.id, safe='')}", headers)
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


def _configured_endpoint(cfg, base_url, provider):
    from hermes_cli.config import _expand_env_vars, is_provider_enabled
    from hermes_cli.model_switch_providers import _display_prefix, _entry_base_url, _entry_credentials, _entry_api_mode
    from hermes_cli.model_switch_providers import _extra_headers_from_config
    from hermes_cli.providers import custom_provider_slug
    from hermes_cli.runtime_provider_custom import named_custom_provider_config_path

    effective = _expand_env_vars(cfg)

    def matches(entry):
        if not isinstance(entry, dict) or not is_provider_enabled(entry):
            return False
        url = _entry_base_url(entry, ("base_url", "api", "url"))
        try:
            return isinstance(url, str) and _normalize_endpoint(url) == base_url
        except AuthorityRefusal:
            return False

    name = custom_provider_slug(provider)
    found = named_custom_provider_config_path(name, effective)
    if found and matches(effective[found[0]][found[1]]):
        section, key = found
        prefix = f"providers.{key}" if section == "providers" else section
        return cfg[section][key], prefix, name

    # A legacy picker row can group several per-model entries under their common name.
    entries = effective.get("custom_providers")
    candidates = []
    if isinstance(entries, list):
        for index, entry in enumerate(entries):
            if not matches(entry) or not isinstance(name := entry.get("name"), str) or not name.strip():
                continue
            slug = custom_provider_slug(_display_prefix(name))
            if provider == slug or (provider.startswith(slug + "-") and provider[len(slug) + 1:].isdigit()):
                credentials = _entry_credentials(entry, "key_env", "api_key_env")[2]
                headers = _extra_headers_from_config(entry)
                candidates.append((index, custom_provider_slug(name), (credentials, _entry_api_mode(entry), headers)))
    if candidates:
        index, route, identity = candidates[0]
        if (all(candidate[2] == identity for candidate in candidates)
                and named_custom_provider_config_path(route, effective) == ("custom_providers", index)):
            return cfg["custom_providers"][index], "custom_providers", route
        raise AuthorityRefusal("model_endpoint_failed", detail="The legacy endpoint name is ambiguous.")

    entry = effective.get("model")
    if provider == "custom" and matches(entry) and entry.get("provider") == "custom":
        return cfg["model"], "model", None
    raise AuthorityRefusal("model_endpoint_failed", detail="The configured endpoint has changed. Reopen /model.")


def _configured_headers(connection, base_url, provider):
    from agent.command_token_source import materialize_probe_api_key
    from gateway.run import _profile_runtime_scope
    from hermes_cli.auth_declared_providers import custom_catalog_probe_api_key
    from hermes_cli.config import load_config
    from hermes_cli.model_switch import _scoped_key_env
    from hermes_cli.model_switch_providers import _entry_credentials, _extra_headers_from_config

    with _profile_runtime_scope(Path(connection.authority.profile_id)):
        entry, path, _ = _configured_endpoint(load_config(), base_url, provider)
        headers = _extra_headers_from_config(entry)
        if not any(key.lower() == "authorization" for key in headers):
            if path == "model":
                key = custom_catalog_probe_api_key(entry, entry.get("base_url") or base_url)
            else:
                inline, key_env, _ = _entry_credentials(entry, "key_env", "api_key_env")
                key = materialize_probe_api_key(inline or _scoped_key_env(key_env))
            if key:
                headers["Authorization"] = f"Bearer {key}"
        return headers


def _save_model(cfg, base_url, model, provider=None):
    from hermes_cli.managed_scope import managed_config_keys
    from hermes_cli.config_providers import _normalize_provider_models

    entry, prefix, selected_provider = _configured_endpoint(cfg, base_url, provider) if provider else ({}, "", None)
    if selected_provider is None:
        key = "endpoint-" + hashlib.sha256(base_url.encode()).hexdigest()[:12]
        prefix, selected_provider = f"providers.{key}", f"custom:{key}"
        providers = cfg.setdefault("providers", {})
        if not isinstance(providers, dict):
            raise AuthorityRefusal("invalid_params", field="providers", detail="Expected a provider mapping.")
        # Give a bare custom endpoint a named registration without editing model.default.
        settings = {k: entry[k] for k in ("api_key", "api_key_env", "key_env", "key_cmd", "extra_headers",
                                         "ssl_ca_cert", "ssl_verify", "api_mode") if k in entry}
        entry = providers.setdefault(key, {"name": base_url, "base_url": base_url,
                                           "api_mode": "chat_completions", "model": model.id, **settings})
        if not isinstance(entry, dict) or entry.get("base_url") != base_url:
            raise AuthorityRefusal("invalid_params", field=key, detail="The provider name is already in use.")

    entries = entry.get("models", {})
    if isinstance(entries, list):
        entries, _ = _normalize_provider_models(entries)
    elif not isinstance(entries, dict):
        raise AuthorityRefusal("invalid_params", field=prefix, detail="Expected a model mapping or list.")
    metadata = model.model_dump(exclude={"id"}, exclude_none=True, exclude_defaults=True)
    existing = entries.get(model.id)
    entries[model.id] = {**metadata, **(existing if isinstance(existing, dict) else {})}
    entries.pop("__discovered_model_catalog__", None)
    entry["models"] = entries
    entry.pop("models_discovered", None)
    written = (prefix, prefix.partition(".")[0], *(k for k in managed_config_keys() if k.startswith(prefix + ".")))
    return {"base_url": base_url, "provider": selected_provider}, written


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
    headers = await asyncio.to_thread(_configured_headers, connection, base_url, request.provider) if request.provider else {}
    if request.model is None:
        return {"base_url": base_url, "models": await _endpoint_catalog(base_url, headers)}
    model = await _complete_model_metadata(base_url, request.model, headers)
    return await asyncio.to_thread(_write_profile_config, connection,
                                   lambda cfg: _save_model(cfg, base_url, model, request.provider))
