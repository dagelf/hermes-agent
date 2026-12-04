from types import SimpleNamespace

import httpx
import pytest

from gateway.session_contract import SessionRef
from gateway.session_model_endpoint import model_endpoint
from persistence.core.errors import AuthorityRefusal


@pytest.mark.asyncio
async def test_discover_and_save_endpoint_model_with_metadata(monkeypatch):
    from gateway import session_local, session_tui_config
    from hermes_cli import managed_scope

    paths = []

    def respond(request):
        assert "Authorization" not in request.headers
        paths.append(request.url.path)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [
                {"id": "test/model", "context_length": 32768},
                {"id": "--global bogus"},
            ]})
        return httpx.Response(200, json={
            "id": "test/model", "max_output_tokens": 4096, "supported_parameters": ["temperature"],
        })

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    monkeypatch.setattr(session_local, "authorize_local_source", lambda *_: True)
    monkeypatch.setattr(session_tui_config, "_authorize_write", lambda *_: None)
    monkeypatch.setattr(managed_scope, "managed_config_keys", set)
    config = {"providers": {"other": {"base_url": "http://localhost:8000/v1"}}}
    monkeypatch.setattr(session_tui_config, "_write_profile_config", lambda _, edit: edit(config)[0])
    ref = SessionRef("test-profile", "test-session")
    authority = SimpleNamespace(runner=None, sessions={ref.session_id: SimpleNamespace(source="tui")})
    connection = SimpleNamespace(native_owner=True, authority=authority)
    request = {"session_id": ref.session_id, "base_url": "http://localhost:8000"}

    catalog = await model_endpoint(connection, ref, request)
    assert catalog["base_url"] == "http://localhost:8000/v1"
    assert [row["id"] for row in catalog["models"]] == ["test/model"]
    result = await model_endpoint(connection, ref, {**request, "model": catalog["models"][0]})
    provider = config["providers"][result["provider"].removeprefix("custom:")]
    assert provider["models"]["test/model"] == {
        "context_length": 32768, "max_completion_tokens": 4096, "supported_parameters": ["temperature"],
    }
    assert config["providers"]["other"] == {"base_url": "http://localhost:8000/v1"}
    assert paths == ["/v1/models", "/v1/models/test/model"]


@pytest.mark.asyncio
async def test_endpoint_probe_requires_a_native_owner():
    ref = SessionRef("test-profile", "test-session")
    with pytest.raises(AuthorityRefusal, match="permission_denied"):
        await model_endpoint(SimpleNamespace(native_owner=False), ref, {
            "session_id": ref.session_id, "base_url": "http://localhost:8000",
        })
