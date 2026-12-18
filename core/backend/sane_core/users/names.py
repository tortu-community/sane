# SPDX-License-Identifier: Apache-2.0
"""What to call a user: their label.

The rule, in one place: a user is shown by their display name; without one,
by their username. Every account has a username (see
:mod:`sane_core.auth.username_rules`), so the email never shows through a
label; the email fallback is only a safety net for a row read without one.
Use :func:`user_label` wherever Sane shows or writes down who someone is,
rather than picking fields by hand. The email stays the account's sign-in
key and is still shown where an account is managed (the person's own account
page, the admin user list, invites).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

# The username rules live with sign-in; re-exported here, where they started.
from sane_core.auth.username_rules import USERNAME_MAX, clean_username

__all__ = ["USERNAME_MAX", "Labelled", "Person", "clean_username", "label_of", "user_label"]


class Labelled(Protocol):
    """Anything with the three fields :func:`user_label` reads (a ``User`` row)."""

    @property
    def email(self) -> str: ...

    @property
    def display_name(self) -> str | None: ...

    @property
    def username(self) -> str | None: ...


def label_of(*, email: str, display_name: str | None, username: str | None) -> str:
    """The rule itself, for a query that selected the three columns, not the row."""
    return (display_name or "").strip() or (username or "").strip() or email


def user_label(user: Labelled) -> str:
    """How Sane shows *user*: display name, else username (else email, as a safety net)."""
    return label_of(email=user.email, display_name=user.display_name, username=user.username)


@dataclass(frozen=True)
class Person:
    """The three fields a label is made of, for queries that skip the whole row."""

    email: str
    display_name: str | None
    username: str | None

    @property
    def label(self) -> str:
        """How Sane shows this person (:func:`user_label`)."""
        return user_label(self)
