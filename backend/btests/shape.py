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


def looks_like_html(body: str) -> bool:
    head = body[:4096].lower()
    return "<html" in head or "<!doctype html" in head
