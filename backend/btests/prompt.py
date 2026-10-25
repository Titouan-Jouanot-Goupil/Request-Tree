"""Asking for credentials, and forgetting them afterwards.

The generated script never bakes credentials in -- it reads them from
environment variables named after the form fields it found, and refuses to start
if one is missing. This asks for exactly those, holds them in memory for the one
subprocess that needs them, and lets them go.

Nothing is written to disk and nothing is passed on the command line: argv is
world-readable through `ps`, while a subprocess environment is not. The runner
container has a read-only root filesystem and a tmpfs for /tmp, so there is
nowhere for them to end up even by accident.
"""
from __future__ import annotations

import getpass
import os
import re
import sys

#: Variables whose value should be echoed as it is typed. A username is not a
#: secret and getting it wrong wastes a whole run against a remote server.
_VISIBLE = re.compile(r"USER|LOGIN|LOGON|UID|MAIL|ACCOUNT|IDENTIFIANT", re.I)


class NoCredentials(RuntimeError):
    """Nothing to ask with, and nothing supplied."""


def interactive() -> bool:
    return sys.stdin.isatty()


def describe(variable: str) -> str:
    """`RT_J_USERNAME` -> `j_username`, the form field it fills."""
    return variable.removeprefix("RT_").lower()


def collect(variables: list[str], *, allow_prompt: bool = True, out=None) -> dict[str, str]:
    """Values for ``variables``, from the environment or from the terminal.

    Raises :class:`NoCredentials` rather than guessing: a run that silently
    substitutes an empty password produces a login page and a confusing pile of
    extraction warnings twenty steps later.
    """
    out = out or sys.stderr
    values: dict[str, str] = {}
    missing: list[str] = []

    for variable in variables:
        supplied = os.environ.get(variable, "").strip()
        if supplied:
            values[variable] = supplied
        else:
            missing.append(variable)

    if not missing:
        return values

    if not (allow_prompt and interactive()):
        raise NoCredentials(
            "no terminal to ask on and these are unset: " + " ".join(missing) + ". "
            "Either run with `docker compose -f compose.test.yml run --rm tests`, "
            "or set them in the environment."
        )

    print(
        "\n  This chain needs values the generated script deliberately does not\n"
        "  carry: the credentials it signs in with, and any identifier the page\n"
        "  minted itself -- which is usually a bearer value, so writing it into a\n"
        "  shareable file would make that file a credential.\n"
        "\n  They are used for this run only: held in memory, passed to the\n"
        "  script's environment, never written anywhere, and gone when this\n"
        "  container exits.\n",
        file=out,
        flush=True,
    )
    for variable in missing:
        field = describe(variable)
        for attempt in range(3):
            if _VISIBLE.search(variable):
                value = input(f"  {field}: ").strip()
            else:
                value = getpass.getpass(f"  {field} (hidden): ").strip()
            if value:
                values[variable] = value
                break
            print(
                f"  {field} cannot be empty -- the script rejects an empty value "
                f"the same way it rejects an unset one.",
                file=out,
            )
        else:
            raise NoCredentials(f"no value given for {field}")
    print("", file=out, flush=True)
    return values
