"""What a business case declares.

Everything specific to one capture lives in one of these: the file, how to find
the request that matters inside it, the shape the tree should come out as, and
what the replayed page must look like. The harness knows nothing about any
particular site.

That separation is the point. A capture goes stale -- the site changes, the
account expires, the whole workflow is replaced -- and when it does, the fix is
to edit or delete one file under `cases/`, never to touch the harness. Adding a
capture is the same move in reverse: drop the `.har` into `captures/`, copy the
nearest case, and run the analyser to fill in the numbers.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .shape import Check


@dataclass(frozen=True)
class Target:
    """How to find the one request the case is about.

    By path, not by index and not by URL substring. Indexes move when a capture
    is re-exported, and a substring is treacherous: `/Eplug/Agenda/Agenda.asp`
    matches the `aspxtoasp.aspx?url=/Eplug/Agenda/Agenda.asp` redirector two
    requests earlier, which is a different request with a different chain.

    A `;jsessionid=...` on the path is ignored: it is the capturing session's,
    and changes with every capture of the same page.
    """

    path: str
    #: Which one, when several requests share the path. `last` is usually right:
    #: a page re-requested after the login is the one that succeeded.
    pick: str = "last"
    method: str | None = None
    status: int | None = None
    #: Text the query string must contain, for an API that serves every call
    #: from one path -- Moodle's `service.php?info=<method name>`, say.
    query: str | None = None


@dataclass(frozen=True)
class CaptureExpectation:
    """Floors, not fingerprints.

    A capture gets re-taken -- the account changes, the site adds a request, the
    operator clicks one more time -- and the counts move without anything being
    wrong. Pinning them exactly turns every re-capture into a failure that says
    nothing. A floor still catches the thing worth catching: a capture that is
    too thin to contain the workflow at all.
    """

    min_entries: int | None = None
    creator: str | None = None


@dataclass(frozen=True)
class TreeExpectation:
    """The shape of the answer, as the API reports it.

    The counts are floors, for the same reason as in CaptureExpectation: a
    richer capture of the same workflow legitimately yields a longer chain. What
    a floor still catches is the failure that matters -- a chain that collapsed.
    `ancestors_at_least` is the one that earns its keep: it read 10 instead of 28
    on one machine and not another, and nothing else in the output moved.

    The structural fields below it stay exact. "Rooted at the sign-in" is either
    true or it is a bug; there is no richer version of it.
    """

    root_label: str | None = None
    starts_at_login: bool | None = None
    spine_length_at_least: int | None = None
    required_at_least: int | None = None
    ancestors_at_least: int | None = None
    #: (kind, needle) pairs that must appear among the chain's stated reasons,
    #: e.g. ("cookie", "shib_idp_session"). These are the individual edges a
    #: regression tends to drop silently.
    edges: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ReplayExpectation:
    """What running the generated script must produce."""

    status: int = 200
    shape: tuple[Check, ...] = ()
    anti_shape: tuple[Check, ...] = ()
    #: `grab` reporting a field absent from a live response is normal: the
    #: capture passed through pages this chain does not visit. Divergent HTTP
    #: statuses are never normal. Set False to make the notes fatal too.
    tolerate_absent_fields: bool = True
    #: Values to supply for required inputs that are not credentials, as
    #: (variable, spec) pairs. Two specs are understood: "random-hex" and
    #: "random-uuid", each asking for a freshly generated value.
    #:
    #: A client-minted identifier is often a bearer value -- whoever holds it
    #: can read the record it names -- so the generated script refuses to carry
    #: one and demands it in the environment. For a case whose only requirement
    #: is that the identifier be unique, generating one keeps the case
    #: unattended and, unlike reusing a captured id, leaves nothing behind that
    #: would still work tomorrow.
    inputs: tuple[tuple[str, str], ...] = ()
    #: field name -> why this particular one is expected to be missing, and why
    #: the captured value does instead.
    #:
    #: Without this every note reads the same, and a reader cannot tell a known
    #: quirk from something new. A note that is not listed here is reported as
    #: unexplained, which makes it visible the first time it happens.
    known_notes: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class CaptureCase:
    id: str
    title: str
    capture: str
    target: Target
    replay: ReplayExpectation
    tree: TreeExpectation = field(default_factory=TreeExpectation)
    capture_expect: CaptureExpectation = field(default_factory=CaptureExpectation)
    enabled: bool = True
    #: Set False for a capture of a site that cannot be replayed (read-only
    #: archive, service retired). Stages 1 and 2 still run.
    replayable: bool = True
    notes: str = ""
