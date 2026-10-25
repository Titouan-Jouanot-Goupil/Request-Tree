"""river: the store/load round-trip, and the dependency that is invisible in HTTP.

This case exists for one edge. The app signs in, encrypts the timetable in the
browser under an identifier it generated itself, POSTs the ciphertext to
`/api/schedule/store`, and later reads it back with `/api/schedule/load`. The
two requests share that identifier and nothing else; no response anywhere in the
capture contains it.

So the load *cannot be explained* by looking for a value some response handed
out -- which is all the engine used to do. The chain for the load came out as
"the page that referred it", the store was not in it at all, and a replay would
have asked the server to load an identifier it had never been given.

The `client-value` edge is what fixes that, and this is the regression test for
it: a chain of exactly two requests, the second depending on the first through a
value the page minted. The generated script hoists it into one variable that
both steps read -- a store and a load that disagree about it fail in a way that
is very hard to read -- and refuses to supply a value for it at all. An
identifier like this one is a bearer capability: whoever holds it can read the
record it names, and often overwrite it, with no password in sight. So the
script demands it in the environment, and this case generates a fresh one per
run, which keeps it unattended and leaves nothing behind that would still open a
record tomorrow.

Note what this case does *not* claim. The sign-in is in the capture (see
20_river_login.py) but is not an ancestor of this chain, and that is correct:
the timetable travels from the sign-in to the store through the browser's
memory, encrypted on the way, so there is no HTTP-visible link between them. A
capture cannot show what never went over the wire. The generated script says so
too -- it carries the "this chain contains no login" warning -- and it still
replays, because the store step establishes everything the load step needs.
"""
from __future__ import annotations

from ..case import CaptureCase, CaptureExpectation, ReplayExpectation, Target, TreeExpectation
from ..shape import absent, extract, is_json, matches

CASE = CaptureCase(
    id="river-session",
    title="river: a client-minted session id links the store to the load",
    capture="agenda-river.h.minet.net.har",
    target=Target(path="/schedule/api/schedule/load", pick="last", method="POST"),
    capture_expect=CaptureExpectation(min_entries=20, creator="Firefox"),
    tree=TreeExpectation(
        # No login is reachable: the only thing that explains this request is
        # the store that preceded it.
        starts_at_login=False,
        spine_length_at_least=2,
        required_at_least=2,
        edges=(
            # The whole point of the case.
            ("client-value", "session_id"),
        ),
    ),
    replay=ReplayExpectation(
        status=200,
        # The generated script will not carry the captured identifier -- it is a
        # bearer value, and a file that looks like a harmless script is a bad
        # place for one -- so it demands one in the environment. Any value works,
        # because the store step is what establishes it, and a fresh one per run
        # leaves nothing behind that would still open the record tomorrow.
        inputs=(("RT_SESSION_ID", "random-hex"),),
        shape=(
            is_json(),
            # The payload is ciphertext by design -- the server never sees the
            # timetable -- so there is no schedule to look for here. What is
            # being proved is that the round-trip returned the record the first
            # step stored, which means a non-trivial blob under that one key.
            matches(r'"ciphertext"\s*:\s*"[A-Za-z0-9+/=]{500,}"',
                    label="a substantial ciphertext came back"),
            extract(r'"ciphertext"\s*:\s*"(.{12})', label="ciphertext begins"),
        ),
        anti_shape=(
            absent('"error"', why="the API reports failure in the body, not the status",
                   label="not an error payload"),
            # What a load against an identifier the store never established
            # would produce.
            absent('"ciphertext":""', why="the record was empty, so the load found nothing",
                   label="not an empty record"),
        ),
    ),
    notes=(
        "Needs no credentials. RT_SESSION_ID is generated fresh for each run, so "
        "this case is unattended and stores its own record rather than reaching "
        "for the one in the capture."
    ),
)
