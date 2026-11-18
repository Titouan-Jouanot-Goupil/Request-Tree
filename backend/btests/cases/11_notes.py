"""The grades page: the same SSO, then a second CAS hop to another server.

The first half of the flow is the agenda case's -- CAS, Shibboleth SAML2, the
OpenPortal session -- and then it leaves: the portal links to the grades
application on tomcatprod9, a Java server with its own CAS client. That second
sign-in is silent (the CAS session from the first one answers it with a ticket
straight away), but it is a real hop, and it is what this case adds:

  * **Two CAS servers.** The capture signs in at cas6 and at cas, and the
    tomcat app is a CAS client of cas6. Credentials go to both; tickets come
    from both, and each must be read from its own redirect.
  * **`;jsessionid=` in the path.** Tomcat appends the new session to the URL it
    redirects to. The target is matched without it, and the script must follow
    the live redirect rather than replay the captured session id -- which is
    exactly the hardcoding that once made a notes script work for one person,
    once.

Measured on the 2026-11-18 capture (459 requests): spine 16, required 38,
ancestors 39. Floors sit below those, as in the agenda case, so a re-capture
that clicks around more does not fail for nothing.

The page markers are structural only. A grades page is personal data: nothing
here asserts or reports a mark, a course name or the student's name.
"""
from __future__ import annotations

from ..case import CaptureCase, CaptureExpectation, ReplayExpectation, Target, TreeExpectation
from ..shape import absent, contains, contains_all, count_at_least, extract, is_html

CASE = CaptureCase(
    id="notes",
    title="CAS -> SAML2 -> portal -> a second CAS hop to the grades page",
    capture="notes.har",
    target=Target(path="/dossier-pedagogique/MesNotes", pick="last", method="GET", status=200),
    capture_expect=CaptureExpectation(min_entries=300, creator="Firefox"),
    tree=TreeExpectation(
        root_label="credentials submitted",
        starts_at_login=True,
        spine_length_at_least=13,
        required_at_least=28,
        ancestors_at_least=28,
        edges=(
            ("cookie", "shib_idp_session"),
            ("token", "SAMLResponse"),
            # The tomcat app's own session, set when its CAS ticket is accepted.
            ("cookie", "JSESSIONID"),
        ),
    ),
    replay=ReplayExpectation(
        status=200,
        shape=(
            is_html(),
            contains("<title>Mon dossier pédagogique</title>", label="the grades page title"),
            # One tab per academic year, and the panes they switch between.
            contains('id="bdn-tabContent"', label="the academic-year tabs"),
            contains_all(("Moyenne", "ECTS", "Note", "Semestre"), label="the grade columns"),
            # The rows of the transcript, nested by level. One is the floor: a
            # first-year student early in the year may have very few.
            count_at_least('class="row niveau', 1, label="transcript rows"),
            # Reported, never asserted -- and only the years, never a mark.
            extract(r'id="bdn-(\d{4})-tab"', label="first academic year shown"),
        ),
        anti_shape=(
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
        ),
        # Same portal pages as the agenda, so the same values the live pages
        # no longer print or build in script.
        tolerate_absent_fields=True,
        known_notes=(
            (
                "auth",
                "built in JavaScript: the page writes \"'?auth=' + providerName\", "
                "so the value only exists once a browser runs that line. A fixed "
                "provider name, so the captured one is still sent.",
            ),
        ),
    ),
    notes="Credentials are the university account. Needs outbound HTTPS to imtbs-tsp.eu.",
)
