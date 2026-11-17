"""Credentials a capture should not be carrying.

Browsers usually scrub password fields when they export a HAR, writing a
placeholder in their place. Not always: a capture of a CAS sign-in once arrived
with the real password in both login requests. Nothing in the analysis needs it
-- replay scripts read credentials from the environment -- but the file still
holds it, and so does every `.har` exported from it, since entries are copied
verbatim.

So the upload says so. It names the requests and the fields, never the value:
the point is to tell someone their password is sitting in a file, not to show
it to whoever happens to be looking at the screen.
"""
from __future__ import annotations

import re

from .graph import CREDENTIAL_PARAM

#: What exporters and people write instead of a real secret.
_PLACEHOLDER = re.compile(
    r"^(placeholder[\w-]*|\*+|x+|•+|redacted|\[redacted\]|<redacted>|hidden|\[hidden\]"
    r"|filtered|\[filtered\]|undefined|null)$",
    re.I,
)


def _is_placeholder(value: str) -> bool:
    return not value.strip() or bool(_PLACEHOLDER.match(value.strip()))


def credential_leaks(records: list[dict]) -> list[dict]:
    """Where a capture holds what looks like a real password.

    ``records`` are stored entries (`entries.json` rows). Returns one item per
    request and field -- ``{entry, method, host, path, field}`` -- and never the
    value itself.
    """
    found: list[dict] = []
    for index, record in enumerate(records):
        where = {
            "entry": record.get("id", index),
            "method": record.get("method", ""),
            "host": record.get("host", ""),
            "path": record.get("path", ""),
        }
        for param in record.get("postParams") or []:
            name = param.get("name") or ""
            if CREDENTIAL_PARAM.search(name) and not _is_placeholder(param.get("value") or ""):
                found.append({**where, "field": name})
        for header in record.get("reqHeaders") or []:
            # Basic auth is the username and password, base64-encoded: reversible
            # by anyone, so it is a password in the clear.
            if (header.get("name") or "").lower() == "authorization" and (
                header.get("value") or ""
            ).lower().startswith("basic "):
                found.append({**where, "field": "Authorization (Basic)"})
    return found
