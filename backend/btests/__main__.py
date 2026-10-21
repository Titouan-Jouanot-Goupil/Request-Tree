"""Entry point: `python -m btests`."""
from __future__ import annotations

import argparse
import sys

from . import runner


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="btests",
        description="Tests metiers: drive the production image end to end against a real capture.",
    )
    parser.add_argument("--list", action="store_true", help="show the cases and exit")
    parser.add_argument(
        "--only",
        action="append",
        metavar="ID",
        help="run only this case, repeatable (ids come from --list)",
    )
    parser.add_argument(
        "--no-credentials",
        action="store_true",
        help="never prompt; skip the stages that need a live sign-in",
    )
    parser.add_argument("--base-url", help="server under test (default $RT_BASE_URL)")
    parser.add_argument("--capture-dir", help="where the .har files are (default $RT_CAPTURE_DIR)")
    parser.add_argument("--timeout", type=float, help="seconds a replay may take")
    parser.add_argument(
        "--keep-session",
        action="store_true",
        help="leave the uploaded capture on the server, to inspect it in the UI",
    )
    parser.add_argument("--no-colour", action="store_true")
    args = parser.parse_args(argv)

    if args.list:
        rows = runner.catalogue()
        width = max((len(row[0]) for row in rows), default=4)
        print(f"{'id'.ljust(width)}  kind      title")
        for identity, kind, title in rows:
            print(f"{identity.ljust(width)}  {kind:<9} {title}")
        print(f"\n{len(rows)} case(s). Add one: see backend/btests/cases/10_agenda.py")
        return 0

    settings = runner.settings_from_env(
        base_url=args.base_url,
        capture_dir=args.capture_dir,
        timeout=args.timeout,
        only=args.only,
        keep=args.keep_session or None,
        allow_prompt=False if args.no_credentials else None,
        colour=False if args.no_colour else None,
    )
    return runner.run(settings)


if __name__ == "__main__":
    sys.exit(main())
