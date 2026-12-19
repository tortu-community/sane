"""A username for a test sign-up, made from its email (sign-ups need one)."""

from __future__ import annotations

import re


def username_for(email: str) -> str:
    """The email's local part as a valid username (3+ of ``A-Z a-z 0-9 . _ -``)."""
    name = re.sub(r"[^A-Za-z0-9._-]", "-", email.partition("@")[0])
    return name if len(name) >= 3 else f"{name}-user"
