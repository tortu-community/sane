# SPDX-License-Identifier: Apache-2.0
"""What Sane calls a user: ``user_label`` and the provider username it keeps."""

from __future__ import annotations

import pytest

from sane_core.users import USERNAME_MAX, clean_username, label_of, user_label
from sane_core.users.names import Person


@pytest.mark.parametrize(
    ("display_name", "username", "expected"),
    [
        ("Doug Daulton", "dougdaulton", "Doug Daulton"),
        (None, "dougdaulton", "dougdaulton"),
        ("   ", "dougdaulton", "dougdaulton"),
        (None, None, "doug@example.com"),
        ("", "", "doug@example.com"),
        (None, "  ", "doug@example.com"),
    ],
)
def test_label_is_display_name_then_username_then_email(
    display_name: str | None, username: str | None, expected: str
) -> None:
    person = Person(email="doug@example.com", display_name=display_name, username=username)
    assert user_label(person) == expected
    assert person.label == expected
    assert (
        label_of(email="doug@example.com", display_name=display_name, username=username) == expected
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("dougdaulton", "dougdaulton"),
        ("  doug  ", "doug"),
        ("doug.daulton@example.com", "doug.daulton@example.com"),
        ("Jos\u0065\u0301", "Jos\u00e9"),  # NFC: e + combining accent becomes é
        ("Ana María", "Ana María"),
        ("x" * USERNAME_MAX, "x" * USERNAME_MAX),
        ("x" * (USERNAME_MAX + 1), None),
        ("", None),
        ("   ", None),
        ("tab\there", None),
        ("bell\x07", None),
        ("del\x7f", None),
        ("rtl\u202eoverride", None),
        ("zero\u200bwidth", None),
        ("line\u2028sep", None),
        ("private\ue000use", None),
        (None, None),
        (7, None),
        (True, None),
        (["doug"], None),
        ({"u": "doug"}, None),
    ],
)
def test_clean_username(raw: object, expected: str | None) -> None:
    assert clean_username(raw) == expected
