"""Display name and preferred language: the service and GET/PATCH /auth/me."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.auth.service import create_user
from sane_core.users import UNSET, UnsupportedLanguageError, update_profile
from tests.usernames import username_for

EMAIL = "pat@example.com"
PASSWORD = "correct-horse-battery-staple"


async def test_update_profile_sets_keeps_and_clears(db_session: AsyncSession) -> None:
    user = await create_user(db_session, email=EMAIL, password=PASSWORD)
    assert (user.display_name, user.preferred_language) == (None, None)

    await update_profile(db_session, user, display_name="  Pat   Lee ", preferred_language="es-mx")
    assert (user.display_name, user.preferred_language) == ("Pat Lee", "es-MX")

    await update_profile(db_session, user, preferred_language="fr")  # name left alone
    assert (user.display_name, user.preferred_language) == ("Pat Lee", "fr")

    await update_profile(db_session, user, display_name="   ", preferred_language=None)
    assert (user.display_name, user.preferred_language) == (None, None)

    await update_profile(db_session, user, display_name="Pat")
    await update_profile(db_session, user, display_name=None)
    assert user.display_name is None

    await update_profile(db_session, user, display_name=UNSET)
    assert repr(UNSET) == "UNSET"


async def test_update_profile_refuses_bad_values_before_changing_anything(
    db_session: AsyncSession,
) -> None:
    user = await create_user(db_session, email=EMAIL, password=PASSWORD)
    with pytest.raises(UnsupportedLanguageError):
        await update_profile(db_session, user, display_name="Pat", preferred_language="de")
    assert user.display_name is None
    with pytest.raises(ValueError, match="at most 200"):
        await update_profile(db_session, user, display_name="x" * 201)


async def _register(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )
    assert response.status_code == 201
    assert response.json()["display_name"] is None
    assert response.json()["preferred_language"] is None


async def test_patch_me_updates_the_profile(client: AsyncClient) -> None:
    await _register(client)
    response = await client.patch(
        "/api/v1/auth/me", json={"display_name": "Pat", "preferred_language": "es-MX"}
    )
    assert response.status_code == 200
    assert response.json()["display_name"] == "Pat"
    assert response.json()["preferred_language"] == "es-MX"

    # Only the fields sent change; null clears one.
    response = await client.patch("/api/v1/auth/me", json={"preferred_language": None})
    assert response.status_code == 200

    me = (await client.get("/api/v1/auth/me")).json()
    assert (me["display_name"], me["preferred_language"]) == ("Pat", None)


@pytest.mark.parametrize(
    "body",
    [
        {"preferred_language": "de"},
        {"preferred_language": "not a tag"},
        {"display_name": "x" * 201},
        {"email": "other@example.com"},
    ],
)
async def test_patch_me_refuses_bad_input(client: AsyncClient, body: dict) -> None:
    await _register(client)
    response = await client.patch("/api/v1/auth/me", json=body)
    assert response.status_code == 422


async def test_patch_me_needs_a_session(client: AsyncClient) -> None:
    response = await client.patch("/api/v1/auth/me", json={"display_name": "Pat"})
    assert response.status_code == 401
