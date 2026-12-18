"""Tests for /api/v1/themes/* routes."""

from __future__ import annotations

from httpx import AsyncClient

from sane_core.themes.models import Theme
from tests.usernames import username_for

EMAIL = "designer@example.com"
PASSWORD = "correct-horse-battery-staple"


async def _register(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )
    assert response.status_code == 201


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


async def test_list_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.get("/api/v1/themes")
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Defaults + list + active
# ---------------------------------------------------------------------------


async def test_list_seeds_defaults_on_first_call(client: AsyncClient) -> None:
    await _register(client)
    response = await client.get("/api/v1/themes")
    assert response.status_code == 200
    names = sorted(t["name"] for t in response.json())
    assert names == ["dark", "neutral"]


async def test_active_theme_is_neutral_after_seed(client: AsyncClient) -> None:
    await _register(client)
    response = await client.get("/api/v1/themes/active")
    assert response.status_code == 200
    assert response.json()["name"] == "neutral"


async def test_get_active_404_when_no_active_theme(client: AsyncClient) -> None:
    """After deleting the active theme, /active 404s until another is activated."""
    await _register(client)
    listing = await client.get("/api/v1/themes")
    neutral = next(t for t in listing.json() if t["name"] == "neutral")
    delete_response = await client.delete(f"/api/v1/themes/{neutral['id']}")
    assert delete_response.status_code == 204
    response = await client.get("/api/v1/themes/active")
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


async def test_create_theme_happy_path(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/themes",
        json={
            "name": "warm-amber",
            "description": "Dark with amber accents",
            "tokens": {"--primary": "oklch(0.7 0.18 60)", "--background": "oklch(0.15 0 0)"},
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "warm-amber"
    assert body["is_active"] is False
    assert body["tokens"]["--primary"] == "oklch(0.7 0.18 60)"


async def test_create_theme_invalid_token_key_returns_422(
    client: AsyncClient,
) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/themes",
        json={"name": "bad", "tokens": {"not-prefixed": "oklch(0.5 0 0)"}},
    )
    assert response.status_code == 422


async def test_create_theme_token_with_semicolon_returns_422(
    client: AsyncClient,
) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/themes",
        json={
            "name": "injection",
            "tokens": {"--primary": "oklch(0.5 0 0); background: red"},
        },
    )
    assert response.status_code == 422


async def test_create_theme_duplicate_name_returns_409(client: AsyncClient) -> None:
    await _register(client)
    payload = {"name": "dup", "tokens": {"--primary": "oklch(0.5 0 0)"}}
    first = await client.post("/api/v1/themes", json=payload)
    assert first.status_code == 201
    second = await client.post("/api/v1/themes", json=payload)
    assert second.status_code == 409


async def test_get_unknown_theme_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.get("/api/v1/themes/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404


async def test_get_theme_by_id_returns_theme(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/themes",
        json={"name": "fetchable", "tokens": {"--primary": "oklch(0.5 0 0)"}},
    )
    theme_id = create.json()["id"]
    response = await client.get(f"/api/v1/themes/{theme_id}")
    assert response.status_code == 200
    assert response.json()["id"] == theme_id


async def test_update_theme_name_only(client: AsyncClient) -> None:
    """Renaming a theme (no collision) exercises the slug-update branch."""
    await _register(client)
    create = await client.post(
        "/api/v1/themes",
        json={"name": "original", "tokens": {"--primary": "oklch(0.5 0 0)"}},
    )
    response = await client.patch(f"/api/v1/themes/{create.json()['id']}", json={"name": "renamed"})
    assert response.status_code == 200
    assert response.json()["name"] == "renamed"


async def test_token_value_exceeding_max_length_returns_422(
    client: AsyncClient,
) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/themes",
        json={"name": "toolong", "tokens": {"--primary": "oklch(0.5 0 0)" + "x" * 300}},
    )
    assert response.status_code == 422


async def test_update_theme(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/themes",
        json={"name": "start", "tokens": {"--primary": "oklch(0.5 0 0)"}},
    )
    theme_id = create.json()["id"]
    response = await client.patch(
        f"/api/v1/themes/{theme_id}",
        json={"description": "updated", "tokens": {"--primary": "oklch(0.7 0.1 60)"}},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["description"] == "updated"
    assert body["tokens"]["--primary"] == "oklch(0.7 0.1 60)"


async def test_update_unknown_theme_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.patch(
        "/api/v1/themes/00000000-0000-0000-0000-000000000000",
        json={"description": "x"},
    )
    assert response.status_code == 404


async def test_update_rejects_duplicate_name_on_rename(client: AsyncClient) -> None:
    await _register(client)
    first = await client.post(
        "/api/v1/themes",
        json={"name": "first", "tokens": {"--primary": "oklch(0.5 0 0)"}},
    )
    await client.post(
        "/api/v1/themes",
        json={"name": "second", "tokens": {"--primary": "oklch(0.5 0 0)"}},
    )
    response = await client.patch(f"/api/v1/themes/{first.json()['id']}", json={"name": "second"})
    assert response.status_code == 409


async def test_update_tokens_also_validated(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/themes",
        json={"name": "valid", "tokens": {"--primary": "oklch(0.5 0 0)"}},
    )
    response = await client.patch(
        f"/api/v1/themes/{create.json()['id']}",
        json={"tokens": {"bad-key": "oklch(0.5 0 0)"}},
    )
    assert response.status_code == 422


async def test_delete_theme(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/themes",
        json={"name": "gone", "tokens": {"--primary": "oklch(0.5 0 0)"}},
    )
    theme_id = create.json()["id"]
    response = await client.delete(f"/api/v1/themes/{theme_id}")
    assert response.status_code == 204
    follow_up = await client.get(f"/api/v1/themes/{theme_id}")
    assert follow_up.status_code == 404


async def test_delete_unknown_is_idempotent(client: AsyncClient) -> None:
    await _register(client)
    response = await client.delete("/api/v1/themes/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 204


# ---------------------------------------------------------------------------
# Activation
# ---------------------------------------------------------------------------


async def test_activate_theme_deactivates_previous_active(
    client: AsyncClient,
) -> None:
    await _register(client)
    listing = await client.get("/api/v1/themes")
    dark = next(t for t in listing.json() if t["name"] == "dark")
    response = await client.post(f"/api/v1/themes/{dark['id']}/activate")
    assert response.status_code == 200
    assert response.json()["is_active"] is True
    # Verify neutral is now deactivated
    active = await client.get("/api/v1/themes/active")
    assert active.json()["name"] == "dark"


async def test_activate_unknown_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post("/api/v1/themes/00000000-0000-0000-0000-000000000000/activate")
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------------


async def test_other_users_themes_not_visible(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={"email": "u1@example.com", "username": "u1-user", "password": PASSWORD},
    )
    await client.post(
        "/api/v1/themes",
        json={"name": "u1-only", "tokens": {"--primary": "oklch(0.5 0 0)"}},
    )

    await client.post("/api/v1/auth/logout")
    client.cookies.clear()
    await client.post(
        "/api/v1/auth/register",
        json={"email": "u2@example.com", "username": "u2-user", "password": PASSWORD},
    )
    listing = await client.get("/api/v1/themes")
    names = [t["name"] for t in listing.json()]
    assert "u1-only" not in names


# ---------------------------------------------------------------------------
# Repr smoke
# ---------------------------------------------------------------------------


def test_theme_repr() -> None:
    theme = Theme(
        id="t-1",
        owner_id="u-1",
        name="neutral",
        description="",
        tokens={},
        is_active=True,
    )
    assert "neutral" in repr(theme)
    assert "True" in repr(theme)
