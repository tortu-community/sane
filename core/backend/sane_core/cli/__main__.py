"""Entry point for ``python -m sane_core.cli``.

Top-level argparse with one subparser per command group. Each group's
handler lives in its own module.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sane_core.cli.admin import add_admin_subparser
from sane_core.cli.connections import add_connections_subparser
from sane_core.cli.db import add_db_subparser
from sane_core.cli.demo import add_demo_subparser
from sane_core.cli.jobs import add_jobs_subparser
from sane_core.cli.users import add_users_subparser


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m sane_core.cli",
        description="Sane operator CLI",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    add_admin_subparser(subparsers)
    add_connections_subparser(subparsers)
    add_db_subparser(subparsers)
    add_demo_subparser(subparsers)
    add_jobs_subparser(subparsers)
    add_users_subparser(subparsers)

    args = parser.parse_args(argv)
    handler = args.func
    result = handler(args)
    if asyncio.iscoroutine(result):
        result = asyncio.run(result)
    return int(result or 0)


if __name__ == "__main__":
    sys.exit(main())
