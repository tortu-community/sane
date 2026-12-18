"""The error envelope keeps its slug and says its message in the caller's language."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.testclient import TestClient
from httpx import AsyncClient

from sane_core.errors import (
    NotFoundError,
    SaneError,
    error_response,
    localized_message,
)
from sane_core.i18n import catalog
from sane_core.i18n.locale import use_locale
from sane_core.main import create_sane_app
from sane_core.tenancy.groups import GroupError

PASSWORD = "correct-horse-battery-staple"


class _OwnError(SaneError):
    slug = "widget_jammed"
    status = 409


def _client_raising(exc: Exception) -> TestClient:
    router = APIRouter()

    @router.get("/_boom")
    async def _boom() -> dict:
        raise exc

    return TestClient(create_sane_app(extra_routers=[router]), raise_server_exceptions=False)


def test_unkeyed_error_keeps_its_words_in_english_and_goes_generic_elsewhere() -> None:
    with _client_raising(NotFoundError("Widget 7 is gone.")) as client:
        english = client.get("/_boom", headers={"Accept-Language": "en-GB"})
        spanish = client.get("/_boom", headers={"Accept-Language": "es-MX,es;q=0.9"})
    assert english.json()["message"] == "Widget 7 is gone."
    assert english.headers["content-language"] == "en-GB"
    assert spanish.json()["error"] == "not_found"
    assert spanish.json()["message"] == "No se encontró."
    assert spanish.headers["content-language"] == "es-MX"


def test_keyed_error_is_translated_with_its_params() -> None:
    exc = GroupError("unknown_role", params={"role": "chef"})
    assert str(exc) == "Role 'chef' isn't registered."
    with _client_raising(exc) as client:
        resp = client.get("/_boom", headers={"Accept-Language": "fr"})
    assert resp.status_code == 422
    assert resp.json() == {
        "error": "unknown_role",
        "message": "Le rôle 'chef' n'est pas enregistré.",
        "trace_id": resp.json()["trace_id"],
    }


def test_an_apps_own_slug_keeps_its_words_in_every_language() -> None:
    with _client_raising(_OwnError("The widget jammed.")) as client:
        resp = client.get("/_boom", headers={"Accept-Language": "es"})
    assert resp.json()["message"] == "The widget jammed."


def test_localized_message_fallbacks() -> None:
    assert localized_message("internal_error", locale="fr") == (
        "Un problème est survenu de notre côté."
    )
    assert localized_message("widget_jammed", locale="es") == "Widget jammed"
    assert localized_message("internal_error", "Boom", locale="en") == "Boom"
    # A key with no text anywhere falls through to the message.
    assert localized_message("widget_jammed", "Jammed", key="app.error.nope", locale="es") == (
        "Jammed"
    )
    with use_locale("es"):
        assert SaneError().localized_message() == "Algo salió mal de nuestro lado."
        assert NotFoundError(key="sane.error.group_not_found").localized_message("fr") == (
            "Ce groupe n'existe pas."
        )


def test_error_response_translates_the_hint_and_sets_content_language() -> None:
    with use_locale("es"):
        resp = error_response(
            "group_required",
            "Pick a group to work in first.",
            hint="Set the session's active group.",
            key="sane.error.group_required",
            hint_key="sane.error.group_required_hint",
            headers={"Retry-After": "1"},
        )
    assert resp.headers["content-language"] == "es"
    assert resp.headers["retry-after"] == "1"
    assert b"Define el grupo activo" in resp.body


def test_an_override_changes_the_error_message() -> None:
    catalog.put_override("es", "sane.error.group_not_found", "Ese grupo no está.")
    with _client_raising(GroupError("group_not_found")) as client:
        resp = client.get("/_boom", headers={"Accept-Language": "es"})
    assert resp.json()["message"] == "Ese grupo no está."


async def test_a_signed_in_users_language_wins_over_the_header(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": "ana@example.com", "username": "ana", "password": PASSWORD},
    )
    assert resp.status_code == 201
    headers = {"Accept-Language": "es"}
    resp = await client.get("/api/v1/groups/nope/members", headers=headers)
    assert resp.json()["message"] == "Ese grupo no existe."

    resp = await client.patch("/api/v1/auth/me", json={"preferred_language": "fr-CA"})
    assert resp.status_code == 200
    resp = await client.get("/api/v1/groups/nope/members", headers=headers)
    assert resp.status_code == 404
    assert resp.json()["error"] == "group_not_found"
    assert resp.json()["message"] == "Ce groupe n'existe pas."
    assert resp.headers["content-language"] == "fr-CA"


async def test_csrf_refusal_is_translated(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/logout",
        headers={"Origin": "https://evil.example", "Accept-Language": "fr"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"] == "csrf_failed"
    assert resp.json()["message"].startswith("Cette requête provient")
