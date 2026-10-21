"""Tests metiers: acceptance tests for the production image.

Not unit tests. These exercise the whole path a user takes -- upload a real
capture, select a request, generate the replay script, run it against the live
site -- against the image that is about to ship, and report whether the result is
the page the user actually wanted.

Run them with `docker compose -f compose.test.yml run --rm tests`, never from
production. See `backend/btests/cases/` for what is tested and how to add a case.
"""
