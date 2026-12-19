# SPDX-License-Identifier: Apache-2.0
"""The rules a username follows, with nothing that touches the database.

Every account has a username, unique ignoring case. It comes one of three
ways:

* **Authentik** sends it (``preferred_username``), and Authentik owns it:
  :func:`clean_username` decides whether the claim is usable.
* **The person types it** (password sign-up, or choosing one in place of a
  provisional name): :func:`check_chosen_username` holds it to a plain
  character set.
* **Sane makes a provisional one** (:func:`random_provisional_username`) for
  an account that arrives without a name (Google, Microsoft, an email link,
  an account an app or the CLI made). It is ``user-`` and 8 random hex
  digits, never taken from the email, and the account is flagged so the
  person is asked to choose a real one.

This module is a leaf (standard library and :mod:`sane_core.errors` only),
so the ``User`` model can use it. The database side lives in
:mod:`sane_core.auth.usernames`.
"""

from __future__ import annotations

import re
import secrets
import unicodedata

from sane_core.errors import SaneError

#: Longest username kept. Authentik (like Django, which it is built on) caps
#: usernames at 150 characters.
USERNAME_MAX = 150

#: Shortest username a person may type.
CHOSEN_USERNAME_MIN = 3

#: Providers whose ``preferred_username`` claim is the person's username
#: there. Sane keeps it on the user, and the provider owns it: the person
#: can't change it in Sane, and each sign-in there refreshes it. Microsoft's
#: is usually an email or UPN, and Google sends none, so neither is here.
PROVIDERS_WITH_USERNAME = frozenset({"authentik"})

# A typed username: letters, digits, dot, underscore, hyphen.
_CHOSEN = re.compile(rf"[A-Za-z0-9._-]{{{CHOSEN_USERNAME_MIN},{USERNAME_MAX}}}")

# What a provisional username looks like. A person can't choose one of these,
# so a name of this shape always means "not chosen yet".
_PROVISIONAL = re.compile(r"user-[0-9a-f]{8}", re.IGNORECASE)

# Unicode categories a provider's username may not contain: control (Cc),
# format (Cf, which holds the bidi overrides and zero-width characters that
# make one name look like another), surrogate (Cs), private use (Co),
# unassigned (Cn), and the line and paragraph separators (Zl, Zp).
_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


class InvalidUsernameError(SaneError):
    """A typed username breaks the rules (:func:`check_chosen_username`)."""

    slug = "invalid_username"
    status = 422

    def __init__(self) -> None:
        super().__init__(
            key="sane.error.invalid_username",
            params={"min": CHOSEN_USERNAME_MIN, "max": USERNAME_MAX},
        )


class UsernameTakenError(SaneError):
    """Another account has this username (ignoring case).

    Says nothing about emails, so a sign-up that hits it learns nothing about
    which emails have accounts.
    """

    slug = "username_taken"
    status = 409

    def __init__(self) -> None:
        super().__init__(key="sane.error.username_taken")


class UsernameNotEditableError(SaneError):
    """The person can't change this username in Sane.

    Either it is already chosen (only a provisional one can be replaced), or
    the sign-in provider owns it (Authentik).
    """

    slug = "username_not_editable"
    status = 409

    def __init__(self) -> None:
        super().__init__(key="sane.error.username_not_editable")


def random_provisional_username() -> str:
    """A fresh provisional username: ``user-`` and 8 random hex digits.

    Random, so it reveals nothing about the person. Not checked against the
    database; :func:`sane_core.auth.usernames.new_provisional_username` is
    the one that makes sure it is free.
    """
    return f"user-{secrets.token_hex(4)}"


def is_provisional_shape(name: str) -> bool:
    """Whether *name* looks like a provisional username (any case)."""
    return _PROVISIONAL.fullmatch(name) is not None


def check_chosen_username(raw: object) -> str:
    """A username a person typed, trimmed, or :class:`InvalidUsernameError`.

    3 to 150 characters of letters, digits, ``.``, ``_`` and ``-``, and not
    the shape of a provisional name (``user-`` and 8 hex digits). Case is
    kept; uniqueness ignores it.
    """
    if not isinstance(raw, str):
        raise InvalidUsernameError
    value = raw.strip()
    if _CHOSEN.fullmatch(value) is None or is_provisional_shape(value):
        raise InvalidUsernameError
    return value


def clean_username(raw: object) -> str | None:
    """A provider's username claim as Sane keeps it, or ``None`` when it won't do.

    Takes a string of 1 to :data:`USERNAME_MAX` characters after NFC
    normalization and trimming, with no control, format, private-use,
    unassigned or line-separator characters. Anything else (a missing claim,
    a number, a list, a blank or too-long string, a hidden character) gives
    ``None``; the caller then leaves the stored username as it is.

    Looser than :func:`check_chosen_username` on purpose: the provider owns
    the name, so Sane keeps any name the provider allows that can't hide
    what it says.
    """
    if not isinstance(raw, str):
        return None
    value = unicodedata.normalize("NFC", raw).strip()
    if not value or len(value) > USERNAME_MAX:
        return None
    if any(unicodedata.category(char) in _REFUSED_CATEGORIES for char in value):
        return None
    return value
