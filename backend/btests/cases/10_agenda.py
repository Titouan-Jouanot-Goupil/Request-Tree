"""The reference case: an SSO flow followed all the way to a schedule page.

This is the template. To add a capture, copy this file to `20_<yourname>.py`,
drop the `.har` into `captures/`, and replace the declarations below. Nothing
else needs to change -- the harness reads this and does the rest.

To get the numbers for a new capture, ask the analyser:

    cd backend && python -m app.analyze_cli ../captures/<name>.har \\
        --target-match /the/page/you/want

It prints the root label, the hop count, the ancestor count and the chain it
found. Then pick the page markers by looking at the captured response body of
the target request -- in the website, select it and read the Response tab.

If the site is retired or the account is gone, set `enabled=False` rather than
deleting the file: the declarations are a record of what the flow used to be.
Set `replayable=False` to keep the offline analysis and drop only the live run.

----

The flow: CAS form login -> Shibboleth SAML2 (POST binding) -> ASP.NET session
-> an OpenPortal `.asp` page carrying the week's schedule. 356 requests, of which
28 are mandatory and 13 form the chain.

Every floor here was measured, and each one has caught a real regression:

  spine_length  >=13  a shortest-path walk collapses this to 2, because a
                      session cookie set early creates a cheap edge to the end.
  ancestors     >=28  this read 10 on one machine and 28 on another for weeks.
                      The cause was a bare trailing `?` in a redirect URL, which
                      Python 3.12's urljoin keeps and 3.14's drops. Nothing else
                      in the output moved, which is what made it so hard to find.
  the edges           the SAMLResponse token lives in the body of an aborted
                      request (status 0, no mime type). Gating body scanning on a
                      textual mime type silently deletes the entire SSO hop.

They are floors rather than exact values because a re-capture of the same
workflow proved the point: the counts went 356 -> 482 -> 445 requests and
28 -> 34 -> 38 ancestors simply because the operator clicked around more, while
every structural fact -- the root, the 13+ hops, both load-bearing edges -- held. Exact
counts would have reported four failures and no information.
"""
from __future__ import annotations

from ..case import CaptureCase, CaptureExpectation, ReplayExpectation, Target, TreeExpectation
from ..shape import absent, contains, contains_all, count_at_least, extract, is_html, matches

#: The schedule is a weekly grid, so every day heads a column. Structural, and
#: independent of the date -- which matters, because a live run shows the current
#: week and the capture is from whenever it was taken.
WEEKDAYS = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche")

CASE = CaptureCase(
    id="agenda",
    title="CAS -> Shibboleth SAML2 -> ASP.NET, through to the schedule page",
    capture="schedule.har",
    target=Target(
        # Path-exact, not a URL substring: "/Eplug/Agenda/Agenda.asp" also
        # appears inside the query of the aspxtoasp.aspx redirector two requests
        # earlier, and that is a different request with a different chain.
        path="/Eplug/Agenda/Agenda.asp",
        pick="last",
        # The agenda app also POSTs to its own URL to change the week shown, and
        # that is a different request with a longer chain. The page arrived at by
        # navigation is the one this case is about.
        method="GET",
    ),
    capture_expect=CaptureExpectation(min_entries=300, creator="Firefox"),
    tree=TreeExpectation(
        root_label="credentials submitted",
        starts_at_login=True,
        spine_length_at_least=13,
        required_at_least=28,
        ancestors_at_least=28,
        edges=(
            # The Shibboleth session the IdP grants after the password is accepted.
            ("cookie", "shib_idp_session"),
            # The assertion that carries that login over to the service provider.
            ("token", "SAMLResponse"),
        ),
    ),
    replay=ReplayExpectation(
        status=200,
        shape=(
            is_html(),
            # The grid itself. Five would be a working week; all seven is this
            # application's "semaine complete" view.
            contains_all(WEEKDAYS, label="weekday column headers"),
            # The view picker, which only a logged-in agenda renders.
            contains('name="TypVis"', label="the view selector"),
            contains("Vis-Sem.xsl", label="the week view is the one selected"),
            # The page's own form and script: proof this is the application and
            # not a portal shell or an error page.
            contains('action="Agenda.asp"', label="the agenda form"),
            contains("Agenda.js", label="the agenda script"),
            # At least one event. An empty week is legitimate -- a holiday, a
            # fresh account -- so one is the floor, not a count to match.
            count_at_least("DetEve(", 1, label="scheduled events"),
            matches(r"<TABLE[^>]*>", label="a table to lay the week out in"),
            # Reported, never asserted: these are what make the output readable.
            extract(r"Compteur temps\s*:\s*([^<]+)", label="hours counted"),
            extract(r"<title>([^<]*)</title>", label="page title"),
        ),
        anti_shape=(
            # How a lost session actually presents: HTTP 200 with a login form.
            absent(
                'name="password"',
                why="a password field means the replay was bounced back to CAS",
                label="not the CAS login page",
            ),
            absent(
                'name="SAMLResponse"',
                why="an unposted assertion means the SSO hand-off never completed",
                label="not a stranded SAML form",
            ),
            absent(
                "Vous n'avez pas les droits",
                why="the account reached the portal but not this application",
                label="not an authorisation error",
            ),
        ),
        # Four values cannot be re-extracted from a live run, for three
        # different reasons. None is a fault, and none is a secret or a nonce,
        # so replaying the captured value works -- but a reader deserves to know
        # which is which, and to notice when a fifth one shows up.
        tolerate_absent_fields=True,
        known_notes=(
            (
                "auth",
                "built in JavaScript: the page writes "
                "\"'?auth=' + providerName\", so the value only exists once a "
                "browser runs that line. A fixed provider name, so the captured "
                "one is still sent.",
            ),
            (
                "entityId",
                "not really a dependency: this is the service provider's entity "
                "id, which is the site's own base URL, and the engine matched it "
                "where the portal page happens to link to it. A URL, so the "
                "captured one is still sent.",
            ),
            (
                "sessionIdentification_Portail",
                "the live bridge page renders fewer fields than it did when the "
                "capture was taken. The captured value is no longer sent: it "
                "carries the capturing account's group (843), so it would only "
                "have worked for that account. If the step after it fails, this "
                "is why -- RT_SESSIONIDENTIFICATION_PORTAIL supplies one.",
            ),
            (
                "sessionIdentification_118",
                "same as sessionIdentification_Portail: an account-specific "
                "identifier the live bridge page no longer prints, and no longer "
                "replayed from the capture.",
            ),
        ),
    ),
    notes="Credentials are the university account. Needs outbound HTTPS to imtbs-tsp.eu.",
)
