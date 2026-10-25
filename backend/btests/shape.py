"""Checks on the page a replay actually returned.

"HTTP 200" is not a result. A site that has signed you out answers 200 with a
login page, and a site that has lost your session answers 200 with an empty
shell. So a case says what the page must *look* like, and these are the pieces
it says it with.

Each check is a small object with a label, so the transcript can report what was
looked for and what was found rather than just true or false. Keep them
structural -- a count of events, the presence of a day-of-week header -- and
never date- or user-specific, or the case expires the moment the week changes.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Outcome:
    ok: bool
    label: str
    detail: str
    #: Informational checks report a value and never fail the run.
    advisory: bool = False


class Check:
    label: str
    advisory: bool = False

    def run(self, body: str) -> Outcome:  # pragma: no cover - interface
        raise NotImplementedError


@dataclass(frozen=True)
class contains(Check):
    """A literal that must be present."""

    needle: str
    label: str = ""
    advisory: bool = False

    def run(self, body: str) -> Outcome:
        count = body.count(self.needle)
        return Outcome(
            count > 0,
            self.label or self.needle,
            f"{count} x {self.needle!r}" if count else f"{self.needle!r} not in the page",
        )


@dataclass(frozen=True)
class contains_all(Check):
    """Every one of these must be present -- a set of structural landmarks.

    Reports which ones were missing, not just that something was: "5 of 7
    weekday cells" says far more about what went wrong than "failed".
    """

    needles: tuple[str, ...]
    label: str = ""
    advisory: bool = False

    def run(self, body: str) -> Outcome:
        missing = [needle for needle in self.needles if needle not in body]
        found = len(self.needles) - len(missing)
        return Outcome(
            not missing,
            self.label or f"all of {len(self.needles)}",
            f"{found}/{len(self.needles)}"
            + (f", missing {', '.join(missing[:6])}" if missing else ""),
        )


@dataclass(frozen=True)
class count_at_least(Check):
    """At least ``minimum`` occurrences. Use for repeated structure: rows, events."""

    needle: str
    minimum: int
    label: str = ""
    advisory: bool = False

    def run(self, body: str) -> Outcome:
        count = body.count(self.needle)
        return Outcome(
            count >= self.minimum,
            self.label or self.needle,
            f"{count} found, wanted at least {self.minimum}",
        )


@dataclass(frozen=True)
class absent(Check):
    """A literal that must NOT be present.

    This is how a replay that was bounced to the login page is caught. Choose
    the needle precisely: this page carries `class="AuthentificationMenu"`
    fourteen times, so "must not mention authentification" would fail on a
    perfectly good result.
    """

    needle: str
    why: str = ""
    label: str = ""
    advisory: bool = False

    def run(self, body: str) -> Outcome:
        count = body.count(self.needle)
        return Outcome(
            count == 0,
            self.label or f"no {self.needle!r}",
            f"found {count} x -- {self.why}" if count else "absent, as it should be",
        )


@dataclass(frozen=True)
class matches(Check):
    """A regular expression that must match."""

    pattern: str
    label: str = ""
    advisory: bool = False

    def run(self, body: str) -> Outcome:
        found = re.search(self.pattern, body)
        return Outcome(
            found is not None,
            self.label or self.pattern,
            (found.group(0)[:80] if found else f"no match for /{self.pattern}/"),
        )


@dataclass(frozen=True)
class extract(Check):
    """Pull a value out and report it. Never fails the run.

    For the things that make a transcript worth reading -- how many hours the
    schedule adds up to, which view was selected -- where the value is evidence
    that the page is real, but no particular value is required.
    """

    pattern: str
    label: str = ""
    advisory: bool = True

    def run(self, body: str) -> Outcome:
        found = re.search(self.pattern, body)
        value = (found.group(1) if found and found.groups() else found.group(0)) if found else None
        return Outcome(
            True,
            self.label or self.pattern,
            value.strip()[:120] if value else "not found",
            advisory=True,
        )


@dataclass(frozen=True)
class is_html(Check):
    """The response is an HTML document.

    Worth stating rather than assuming: a target may just as well be a JSON API,
    a CSV export or a file download, and a harness that insists on HTML cannot
    test those at all.
    """

    label: str = "an HTML document"
    advisory: bool = False

    def run(self, body: str) -> Outcome:
        head = body[:4096].lower()
        ok = "<html" in head or "<!doctype html" in head
        return Outcome(ok, self.label, "" if ok else f"starts {body[:90]!r}")


@dataclass(frozen=True)
class is_json(Check):
    """The response parses as JSON, and here is its shape.

    The digest is the point as much as the assertion. For an API target it is
    the most useful line in the transcript: "list of 4, inner lists of 9/0/5/10"
    says the payload is real and populated, where "200 OK" says almost nothing.
    """

    label: str = "valid JSON"
    advisory: bool = False

    def run(self, body: str) -> Outcome:
        try:
            data = json.loads(body)
        except ValueError as error:
            return Outcome(False, self.label, f"{error}; starts {body[:90]!r}")
        return Outcome(True, self.label, _digest(data))


def _digest(data, depth: int = 0) -> str:
    """A one-line description of a parsed payload's structure."""
    if isinstance(data, list):
        if not data:
            return "empty list"
        if depth < 1 and all(isinstance(item, list) for item in data):
            return f"list of {len(data)}, inner lengths " + "/".join(
                str(len(item)) for item in data[:8]
            )
        return f"list of {len(data)}; first item: {_digest(data[0], depth + 1)}"
    if isinstance(data, dict):
        keys = ", ".join(sorted(data)[:8])
        return f"object with {len(data)} key(s): {keys}"
    return f"{type(data).__name__}"
