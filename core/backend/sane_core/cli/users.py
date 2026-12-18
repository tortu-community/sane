"""User accounts from the command line: set a username.

``python -m sane_core.cli users set-username EMAIL USERNAME`` gives an
account a chosen username (the same rules as the screens: 3 to 150 letters,
digits, ``.``, ``_`` or ``-``, unique ignoring case) and clears its
provisional flag. The operator's escape hatch, so it also replaces a name
already chosen. An account that signs in through Authentik gets Authentik's
name back at its next sign-in there, so the command says so. Recorded as
``user.username.update`` with source ``cli``. Needs direct database access;
not an HTTP route.
"""

from __future__ import annotations

import argparse
import sys

from sane_core.auth.service import get_user_by_email
from sane_core.auth.username_rules import InvalidUsernameError, UsernameTakenError
from sane_core.auth.usernames import choose_username
from sane_core.database import get_sessionmaker


def add_users_subparser(subparsers: argparse._SubParsersAction) -> None:
    users = subparsers.add_parser("users", help="User accounts")
    users_sub = users.add_subparsers(dest="users_command", required=True)

    set_username = users_sub.add_parser(
        "set-username", help="Give a user a chosen username (replaces a provisional one)"
    )
    set_username.add_argument("email", help="User email")
    set_username.add_argument("username", help="3 to 150 letters, digits, '.', '_' or '-'")
    set_username.set_defaults(func=_run_set_username)


async def _run_set_username(args: argparse.Namespace) -> int:
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as db:
        user = await get_user_by_email(db, args.email)
        if user is None:
            print(f"No user with email {args.email!r}", file=sys.stderr)
            return 1
        try:
            await choose_username(db, user, args.username, source="cli", force=True)
        except (InvalidUsernameError, UsernameTakenError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        await db.commit()
        print(f"{user.email} now has the username {user.username}.")
        if user.username_owned_by_provider:
            print(
                "This account signs in through Authentik, which owns its username: "
                "its next sign-in there sets Authentik's name again. Change it in "
                "Authentik to make it stick."
            )
        return 0
