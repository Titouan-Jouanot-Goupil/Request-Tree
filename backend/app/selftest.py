"""A self-check the running instance can perform on itself.

Two instances disagreeing about the same capture is almost always one of them
running older code, and that is surprisingly hard to establish from the outside:
the image rebuilds, the fingerprint changes, and the behaviour stays wrong
because the build context was not what you thought it was.

So rather than compare outputs by hand, the server analyses a tiny capture it
carries with it and reports whether the answers are the ones current code gives.
"""
from __future__ import annotations

import json
import urllib.parse

from . import har
from .graph import DependencyGraph

#: Long and varied enough to pass the token filter.
_ASSERTION = "PD94bWwgdmVyc2lvbj0iMS4wIj8+PFJlc3BvbnNlLz4K-fixture"
_TICKET = "ST-selftest-9f3a1b7c4d2e8f06"
_CSRF = "csrf-selftest-4d2e8f06a1b7c93f"


def _entry(method, url, status, *, mime="text/html", body="", params=None,
           headers=None, resp_headers=None):
    request = {
        "method": method, "url": url, "httpVersion": "HTTP/1.1",
        "headers": headers or [], "cookies": [],
        "queryString": [
            {"name": k, "value": v}
            for k, v in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)
        ],
        "headersSize": -1, "bodySize": -1,
    }
    if params:
        request["postData"] = {
            "mimeType": "application/x-www-form-urlencoded",
            "text": "&".join(f"{k}={v}" for k, v in params),
            "params": [{"name": k, "value": v} for k, v in params],
        }
    return {
        "startedDateTime": "2026-01-01T00:00:00.000+00:00", "time": 1,
        "request": request,
        "response": {
            "status": status, "statusText": "", "httpVersion": "HTTP/1.1",
            "headers": resp_headers or [], "cookies": [],
            "content": {"size": len(body), "mimeType": mime, "text": body},
            "redirectURL": "", "headersSize": -1, "bodySize": -1,
        },
        "cache": {}, "timings": {"send": 0, "wait": 1, "receive": 1},
    }


def _fixture() -> list[dict]:
    """A capture shaped like the two regressions that have actually happened."""
    return [
        # 0: the sign-in, handing back a ticket in its Location header
        _entry("POST", "https://idp.test/login", 302,
               params=[("username", "someone"), ("password", "secret-value")],
               resp_headers=[{"name": "Location",
                              "value": f"https://idp.test/landing?ticket={_TICKET}"}]),
        # 1: spends the ticket, and hands out an anti-forgery token
        _entry("GET", f"https://idp.test/landing?ticket={_TICKET}", 200,
               body=f'<meta name="csrf" content="{_CSRF}">'),
        # 2: an unrelated page with no history of its own, redirecting to the
        #    same place. It is a dead end: nothing in the capture explains it.
        _entry("GET", "https://app.test/start", 302,
               resp_headers=[{"name": "Location", "value": "https://app.test/post"}]),
        # 3: reachable two ways -- a redirect from the dead end, which is the
        #    strongest kind of edge there is, and the token from entry 1, which
        #    is weaker but leads back to the sign-in. A walk that only ranks
        #    edges takes the dead end and loses the login. Aborted, with an empty
        #    mime type, carrying the assertion.
        _entry("GET", "https://app.test/post", 0, mime="",
               headers=[{"name": "X-CSRF-Token", "value": _CSRF}],
               body=f'<form action="https://app.test/acs">'
                    f'<input name="SAMLResponse" value="{_ASSERTION}"></form>'),
        # 4: spends the assertion, and redirects to a URL whose only query is a
        #    bare "?" -- a shape that stops being matched the moment URLs are
        #    compared as raw strings on an interpreter whose urljoin drops it.
        _entry("POST", "https://app.test/acs", 302,
               params=[("SAMLResponse", _ASSERTION)],
               resp_headers=[{"name": "Location", "value": "/Default.aspx?"}]),
        # 5: the target of that redirect
        _entry("GET", "https://app.test/Default.aspx?", 200, body="<html>done</html>"),
    ]


def run() -> dict:
    """Check this instance against answers current code is known to give."""
    raw = json.dumps({"log": {"version": "1.2", "creator": {"name": "selftest"},
                              "pages": [], "entries": _fixture()}}).encode()
    results: dict[str, bool] = {}
    try:
        entries, _ = har.parse(raw)
        graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])

        # A body with an empty mime type must still be scanned, or the assertion
        # cannot be traced and whole auth flows drop out of the chain.
        results["scansBodiesWithoutAMimeType"] = any(
            edge.kind == "token" and "SAMLResponse" in edge.why
            for edge in graph.edges_of(4).get(3, [])
        )
        # The chain must prefer the branch that explains the sign-in over the
        # nominally stronger redirect that dead-ends.
        spine, root = graph.spine(5)
        results["chainReachesTheLogin"] = root == "credentials submitted" and spine[0] == 0
        results["tracesTokensAcrossRedirects"] = any(
            edge.kind == "token" for edge in graph.edges_of(1).get(0, [])
        )
        # URL comparison must not depend on the interpreter: a redirect to a
        # bare-"?" URL has to be seen.
        results["matchesUrlsWithAnEmptyQuery"] = any(
            edge.kind == "redirect" for edge in graph.edges_of(5).get(4, [])
        )
    except Exception as exc:  # a broken instance must still report something
        return {"ok": False, "error": str(exc), "checks": results}

    return {"ok": all(results.values()), "checks": results}
