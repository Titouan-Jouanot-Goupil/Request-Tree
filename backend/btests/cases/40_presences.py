"""The attendance summary: CAS straight into a Django portal.

The shortest flow of the set, and the one most like an ordinary website: the
student portal of Télécom SudParis (de.telecom-sudparis.eu) is a Django app
that is a CAS client of cas6. Sign in, CAS redirects back with a ticket, Django
turns it into its own `sessionid` cookie, and every page after that is plain
navigation.

What this case covers that the others do not:

  * **A return URL inside the return URL.** CAS sends the browser back to
    `/accounts/login/?next=https%3A%2F%2Fde.telecom-sudparis.eu%2F...`: the
    `next` value is itself an encoded URL. Substituting it whole, everywhere,
    once produced `curl: (3) Bad hostname`; it must be decoded when read and
    re-encoded only where a request carried it encoded.
  * **Django's own session.** `sessionid` and `csrftoken` are cookies the app
    sets after the CAS ticket is accepted; the jar must carry them, and the
    script must not carry the captured ones.

Measured on the 2026-11-18 capture (115 requests): spine 5, required 8,
ancestors 8.

The page markers are structural only. Attendance is personal data: nothing
here asserts or reports a count, a course or a date.
"""
from __future__ import annotations

from ..case import CaptureCase, CaptureExpectation, ReplayExpectation, Target, TreeExpectation
from ..shape import absent, contains, contains_all, count_at_least, is_html

CASE = CaptureCase(
    id="presences",
    title="CAS -> Django portal, through to the attendance summary",
    capture="presences.har",
    target=Target(path="/etudiants/presences/", pick="last", method="GET", status=200),
    capture_expect=CaptureExpectation(min_entries=50, creator="Firefox"),
    tree=TreeExpectation(
        root_label="credentials submitted",
        starts_at_login=True,
        spine_length_at_least=4,
        required_at_least=6,
        ancestors_at_least=6,
        edges=(
            # The CAS ticket, read from the redirect after the password.
            ("token", "ticket"),
            # Django's session, granted when the ticket is accepted.
            ("cookie", "sessionid"),
        ),
    ),
    replay=ReplayExpectation(
        status=200,
        shape=(
            is_html(),
            contains("Récapitulatif de vos présences", label="the attendance page heading"),
            # The summary table's columns, then the per-session table's.
            contains_all(
                ("Présences (excusées)", "Absences (justifiées)", "Absences (non justifiées)"),
                label="the summary columns",
            ),
            contains_all(("Date", "Présence", "Statut"), label="the per-session columns"),
            # A header row and at least one session. A new student may have
            # only a handful; none at all would still render the header, so one
            # row beyond it is the floor.
            count_at_least("<tr", 2, label="table rows"),
            # Only a signed-in page has the portal's sign-out link.
            contains("Déconnexion", label="signed in (the sign-out link is there)"),
        ),
        anti_shape=(
            absent(
                'name="password"',
                why="a password field means the replay was bounced back to CAS",
                label="not the CAS login page",
            ),
            absent(
                "/accounts/login/",
                why="a link to the portal's own sign-in means its session was not set",
                label="not the portal's sign-in page",
                advisory=True,
            ),
        ),
        tolerate_absent_fields=True,
    ),
    notes="Credentials are the university account. Needs outbound HTTPS to "
    "imtbs-tsp.eu and telecom-sudparis.eu.",
)
