"""Manage admin accounts. The only way an account can be made.

Run inside the container, so it writes to the same data volume the server
reads:

    docker compose exec request-tree python -m app.admin_cli create <username>
    docker compose exec request-tree python -m app.admin_cli passwd <username>
    docker compose exec request-tree python -m app.admin_cli delete <username>
    docker compose exec request-tree python -m app.admin_cli list

The password is asked at the terminal and never appears in the command line or
shell history. --password-stdin reads it from stdin instead, for scripts.
"""
from __future__ import annotations

import argparse
import getpass
import sys

from . import auth


def _password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != first:
        raise auth.AdminError("passwords do not match")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.admin_cli", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("create", "add a new admin"),
        ("passwd", "change an admin's password"),
    ):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("username")
        sub.add_argument("--password-stdin", action="store_true", help="read the password from stdin")
    commands.add_parser("delete", help="remove an admin (signs them out everywhere)").add_argument("username")
    commands.add_parser("list", help="list admins")
    args = parser.parse_args(argv)

    try:
        if args.command == "list":
            for name in auth.list_admins():
                print(name)
        elif args.command == "delete":
            auth.delete_admin(args.username)
            print(f"admin {args.username!r} deleted")
        else:
            password = _password(args.password_stdin)
            auth.set_admin(args.username, password, must_exist=args.command == "passwd")
            print(f"admin {args.username!r} {'created' if args.command == 'create' else 'updated'}")
    except auth.AdminError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        # `docker compose exec -T`, or a pipe: nothing to ask the password on.
        print("\nerror: no password given (needs a terminal, or --password-stdin)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
