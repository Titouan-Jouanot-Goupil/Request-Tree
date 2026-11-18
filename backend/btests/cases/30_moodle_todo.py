"""Moodle's to-do list: SAML into Moodle, then one call to its web-service API.

The dashboard's timeline block ("what is due") is not in the page: the page
loads, then asks `lib/ajax/service.php` for
`core_calendar_get_action_events_by_timesort` and renders the JSON it gets
back. That call is the target.

What this case covers that the others do not:

  * **A choice among identity providers.** Moodle's login page lists every
    institution of IP Paris, each a link with its own `idp=` hash. The capture
    clicked one; reading the first link instead once sent the replay to another
    university's login page. The script must `pick` the captured option, and
    only while the live page still offers it.
  * **RelayState from two sources.** The same return URL is linked from the
    login page and comes back in the IdP's auto-post form; each request must
    take it from its own source.
  * **A session key in the URL.** Every web-service call carries `sesskey=`,
    which Moodle prints into the dashboard page. It is read from there live;
    the captured one belongs to a session that no longer exists.
  * **One path, many calls.** Every call goes to `service.php`, so the target
    is narrowed by the method name in its query.

Measured on the 2026-11-18 capture (335 requests): spine 10, required 21,
ancestors 21.

An empty to-do list is a legitimate answer, so the events are not counted
against a floor: the shape is "Moodle answered this call without an error".
"""
from __future__ import annotations

from ..case import CaptureCase, CaptureExpectation, ReplayExpectation, Target, TreeExpectation
from ..shape import absent, extract, is_json, matches

CASE = CaptureCase(
    id="moodle-todo",
    title="CAS -> SAML2 -> Moodle, then the timeline web-service call",
    capture="todo.har",
    target=Target(
        path="/lib/ajax/service.php",
        query="info=core_calendar_get_action_events_by_timesort",
        pick="last",
        method="POST",
    ),
    capture_expect=CaptureExpectation(min_entries=200, creator="Firefox"),
    tree=TreeExpectation(
        root_label="credentials submitted",
        starts_at_login=True,
        spine_length_at_least=8,
        required_at_least=15,
        ancestors_at_least=15,
        edges=(
            ("cookie", "shib_idp_session"),
            ("token", "SAMLResponse"),
            ("cookie", "MoodleSession"),
            # Read from the dashboard page, sent in the call's URL.
            ("token", "sesskey"),
        ),
    ),
    replay=ReplayExpectation(
        status=200,
        shape=(
            is_json(),
            # Moodle wraps each call's answer as [{"error": false, "data": ...}].
            matches(r'"error"\s*:\s*false', label="the call succeeded"),
            matches(r'"events"\s*:\s*\[', label="a list of events (may be empty)"),
            # Reported, never asserted: the kind of the first thing due.
            extract(r'"modulename"\s*:\s*"([^"]+)"', label="first item's activity type"),
        ),
        anti_shape=(
            # How Moodle refuses a call: HTTP 200, error true, and an errorcode.
            absent(
                '"errorcode"',
                why="Moodle refused the call -- invalidsesskey or servicerequireslogin "
                "mean the session was not carried over",
                label="not a web-service error",
            ),
            absent(
                'name="password"',
                why="a password field means the replay was bounced back to CAS",
                label="not the CAS login page",
            ),
        ),
        tolerate_absent_fields=True,
    ),
    notes="Credentials are the university account. Needs outbound HTTPS to "
    "imtbs-tsp.eu and moodle.ip-paris.fr.",
)
