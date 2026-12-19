"""GET /api/v1/plugins/{id}/page — the core/page-view delivery endpoint
(feature 006, tasks.md T009 + US1 acceptance scenarios).

The fixture ROUTED bindings are inserted into the host route table directly
(the autouse ``_host_state`` fixture restores it); the endpoint resolves via
``host.resolve_page_view`` + the binding factory, needing no entry-point boot.
"""

from __future__ import annotations

from httpx import AsyncClient

from sane_core.plugins import registry
from sane_core.plugins.sockets import host
from tests.plugins.fixtures import PageViewPlugin, RaisingPageViewPlugin
from tests.usernames import username_for

EMAIL = "page-view-tester@example.com"
PASSWORD = "correct-horse-battery-staple"


async def _register(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )


def _bind_good() -> None:
    host.bind_routed("fixture-page-view", PageViewPlugin.fulfills[0])


def _bind_raising() -> None:
    host.bind_routed("fixture-page-view-raising", RaisingPageViewPlugin.fulfills[0])


async def test_page_endpoint_requires_auth(client: AsyncClient) -> None:
    _bind_good()
    response = await client.get(
        "/api/v1/plugins/fixture-page-view/page", params={"path": "/fixture"}
    )
    assert response.status_code == 401


async def test_returns_serialized_schema(client: AsyncClient) -> None:
    _bind_good()
    await _register(client)
    response = await client.get(
        "/api/v1/plugins/fixture-page-view/page", params={"path": "/fixture"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "1.0"
    assert body["title"] == "Fixture Page"
    assert body["blocks"][0]["type"] == "heading"
    assert body["blocks"][0]["text"] == "Fixture at /fixture"
    assert body["blocks"][2]["maturity"] == "planned"


async def test_subpath_resolves_same_fulfiller_with_full_path(client: AsyncClient) -> None:
    """US1 Acceptance Scenario 2 — prefix match, not exact; ctx.path is the
    full sub-path."""
    _bind_good()
    await _register(client)
    response = await client.get(
        "/api/v1/plugins/fixture-page-view/page", params={"path": "/fixture/publish"}
    )
    assert response.status_code == 200
    assert response.json()["blocks"][0]["text"] == "Fixture at /fixture/publish"


async def test_unknown_plugin_id_is_404(client: AsyncClient) -> None:
    _bind_good()
    await _register(client)
    response = await client.get("/api/v1/plugins/no-such-plugin/page", params={"path": "/fixture"})
    assert response.status_code == 404


async def test_id_that_does_not_own_path_is_404(client: AsyncClient) -> None:
    """`id` known-ish but not the owner of `path` → 404 (path not owned)."""
    _bind_good()
    await _register(client)
    response = await client.get(
        "/api/v1/plugins/some-other-plugin/page", params={"path": "/fixture"}
    )
    assert response.status_code == 404


async def test_unclaimed_path_is_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.get(
        "/api/v1/plugins/fixture-page-view/page", params={"path": "/nobody-owns-this"}
    )
    assert response.status_code == 404


async def test_plugin_listing_surfaces_route_prefix(client: AsyncClient) -> None:
    """The ROUTED binding's route_prefix appears in GET /api/v1/plugins so
    the frontend catch-all can resolve the owning plugin (FR-013)."""
    registry.register(PageViewPlugin)
    _bind_good()
    await _register(client)
    response = await client.get("/api/v1/plugins")
    assert response.status_code == 200
    row = next(p for p in response.json() if p["id"] == "fixture-page-view")
    binding = next(b for b in row["fulfills"] if b["socket"] == "core/page-view")
    assert binding["route_prefix"] == "/fixture"
    assert binding["compat"] == "bound"


async def test_raising_render_is_scoped_500_without_leak(client: AsyncClient) -> None:
    """render() raising → attributed 500 via the existing route boundary; no
    stack trace, no secret local leaked (spec.md Edge Cases)."""
    _bind_raising()
    await _register(client)
    response = await client.get(
        "/api/v1/plugins/fixture-page-view-raising/page",
        params={"path": "/fixture-boom"},
    )
    assert response.status_code == 500
    payload = str(response.json())
    assert "fixture-page-view-raising" in payload
    assert "hunter2" not in payload
    assert "Traceback" not in payload
