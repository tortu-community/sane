# SPDX-License-Identifier: Apache-2.0
"""The common-password list (ASVS V6.2.4) and where it is checked."""

from __future__ import annotations

import hashlib
from importlib.resources import files

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.auth.models import User
from sane_core.auth.passwords import (
    MIN_LENGTH,
    CommonPasswordError,
    check_new_password,
    common_passwords,
    is_common_password,
)

REGISTER = "/api/v1/auth/register"

# The bundled file (its source and how it was made: sane_core/auth/data/common_passwords.LICENSE).
LIST_SHA256 = "e3c586dbac096520390029100887041c1568692cfe97bb17b0e444e429e00110"


def test_the_list_ships_in_the_package_unchanged() -> None:
    data = files("sane_core.auth").joinpath("data/common_passwords.txt").read_bytes()
    assert hashlib.sha256(data).hexdigest() == LIST_SHA256
    notice = files("sane_core.auth").joinpath("data/common_passwords.LICENSE").read_text()
    assert "MIT License" in notice and LIST_SHA256 in notice


@pytest.mark.asvs("V6.2.4")
def test_the_list_holds_at_least_3000_passwords_that_meet_the_length_rule() -> None:
    # ASVS asks for the top 3000 passwords that match the policy; shorter
    # ones are refused by length before the list is read.
    assert len(common_passwords()) >= 30_000
    assert all(len(p) >= MIN_LENGTH for p in common_passwords())


@pytest.mark.asvs("V6.2.4")
@pytest.mark.parametrize("password", ["password", "PASSWORD", "Password1", " qwerty123 "])
def test_common_passwords_are_found_whatever_their_case(password: str) -> None:
    assert is_common_password(password)
    with pytest.raises(CommonPasswordError) as raised:
        check_new_password(password)
    assert raised.value.slug == "password_too_common"
    assert raised.value.status == 422


@pytest.mark.parametrize(
    "password", ["correct-horse-battery-staple", "żółw 亀 ласточка", "password1!x"]
)
def test_other_passwords_pass(password: str) -> None:
    assert not is_common_password(password)
    check_new_password(password)


def test_the_file_is_read_once() -> None:
    assert common_passwords() is common_passwords()


@pytest.mark.asvs("V6.2.4")
async def test_sign_up_refuses_a_common_password(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    response = await client.post(
        REGISTER, json={"email": "pat@example.com", "username": "pat", "password": "Baseball1"}
    )

    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "password_too_common"
    assert body["message"].startswith("That password is one of the most common passwords")
    assert "trace_id" in body
    assert await db_session.scalar(select(func.count()).select_from(User)) == 0
    assert "sane_session" not in response.cookies
