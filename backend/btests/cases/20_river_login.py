"""river: sign in and get the timetable back as structured data.

A deliberately different shape from the agenda case, and a useful one to have
alongside it: a single-page app whose login is a JSON POST to its own API, and
whose answer is JSON rather than a page. Nothing about the harness changes to
test it -- which is the thing this file is really here to demonstrate.

The flow is one request. `POST /schedule/api/schedule/fetch` takes the
university credentials, signs in server-side, and answers with four weeks of
events. There is no cookie, no redirect and no token: the dependency graph for
it is a single node, and that is the correct answer rather than a thin one.

Two things this case covers that the agenda case cannot:

  * **A JSON login body.** Credentials have to be lifted out of the raw body
    into RT_* variables. For a long time they were only lifted out of
    form-urlencoded bodies, so a capture like this one produced a script that
    demanded RT_USERNAME and RT_PASSWORD in its header, ignored them, and sent
    the captured values instead -- in a file the same header calls shareable.
    Firefox scrubs this form to PLACEHOLDER_*, so that script could not work at
    all; on a browser that does not scrub, it would have carried a real
    password.

  * **A target that is not a page.** The response is a JSON array, so the shape
    checks are about data: weeks, events, and the fields of an event.
"""
from __future__ import annotations

from ..case import CaptureCase, CaptureExpectation, ReplayExpectation, Target, TreeExpectation
from ..shape import absent, count_at_least, extract, is_json, matches

CASE = CaptureCase(
    id="river-login",
    title="river: a JSON sign-in returning the timetable as data",
    capture="agenda-river.h.minet.net.har",
    target=Target(path="/schedule/api/schedule/fetch", pick="last", method="POST"),
    capture_expect=CaptureExpectation(min_entries=20, creator="Firefox"),
    tree=TreeExpectation(
        # The sign-in is the whole chain: it is the first request of the flow
        # and depends on nothing before it.
        root_label="credentials submitted",
        starts_at_login=True,
        spine_length_at_least=1,
        required_at_least=1,
        ancestors_at_least=1,
    ),
    replay=ReplayExpectation(
        status=200,
        shape=(
            is_json(),
            # Four buckets, one per week the app asks for. Some are legitimately
            # empty -- a holiday week -- so the floor is on the buckets, not on
            # the events inside each one.
            matches(r"^\s*\[\s*\[", label="a list of weeks"),
            count_at_least('"subject"', 1, label="events with a subject"),
            # The fields that make an event an event. Checked as a group,
            # because a payload missing one of them is a schema change worth
            # seeing in full rather than one line at a time.
            matches(
                r'"date"\s*:\s*"\d{2}/\d{2}/\d{4}"',
                label="a date in dd/mm/yyyy",
            ),
            matches(r'"start"\s*:\s*"\d{1,2}:\d{2}"', label="a start time"),
            matches(r'"end"\s*:\s*"\d{1,2}:\d{2}"', label="an end time"),
            matches(r'"places"\s*:\s*\[', label="a room list"),
            matches(r'"type"\s*:\s*"[^"]+"', label="an event type"),
            extract(r'"subject"\s*:\s*"([^"]{4,60})', label="first subject"),
            extract(r'"type"\s*:\s*"([^"]+)"', label="first event type"),
        ),
        anti_shape=(
            # How this API fails: it answers 200 with an error object rather
            # than a status code, so the only way to notice is to look.
            absent('"error"', why="the API reports failure in the body, not the status",
                   label="not an error payload"),
            absent("PLACEHOLDER_USERNAME",
                   why="the scrubbed placeholder was sent instead of a real credential",
                   label="not the scrubbed placeholder"),
        ),
    ),
    notes="Credentials are the university account, same as the agenda case.",
)
