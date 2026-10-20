"""URL comparison must not depend on the Python version.

A trailing bare "?" is semantically nothing, but it does not survive a round
trip through urlsplit/urlunsplit, and whether urljoin preserves it has varied
between releases. Comparing raw strings therefore made the whole graph
interpreter-dependent: the same capture analysed under 3.12 and 3.14 produced
different trees, and the 3.12 one silently lost an entire authentication flow.
"""
import json
import urllib.parse

import pytest

from app import har
from app.graph import DependencyGraph


#: Bound before any patching, so the stand-in cannot recurse into itself.
_REAL_URLJOIN = urllib.parse.urljoin


def old_urljoin(base, url):
    """urljoin as it behaved where the empty query was not preserved."""
    return urllib.parse.urlunsplit(urllib.parse.urlsplit(_REAL_URLJOIN(base, url)))


def test_the_stand_in_really_does_drop_the_question_mark():
    """Otherwise the two tests below would pass for the wrong reason."""
    joined = _REAL_URLJOIN("https://app.test/Login.aspx?", "/Default.aspx?")
    assert joined.endswith("?")
    assert not old_urljoin("https://app.test/Login.aspx?", "/Default.aspx?").endswith("?")


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://x.test/a.aspx?", "https://x.test/a.aspx"),
        ("https://x.test/a.aspx", "https://x.test/a.aspx"),
        ("https://x.test/a.aspx?b=1", "https://x.test/a.aspx?b=1"),
        ("https://x.test/a#", "https://x.test/a"),
        ("https://x.test/a?#", "https://x.test/a"),
        ("", ""),
    ],
)
def test_normalize_url(url, expected):
    assert har.normalize_url(url) == expected


def _capture():
    """A redirect to a URL whose only query is a bare '?'."""
    def entry(method, url, status, *, location=None, body="", params=None):
        request = {
            "method": method, "url": url, "httpVersion": "HTTP/1.1",
            "headers": [], "cookies": [], "queryString": [],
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
                "headers": [{"name": "Location", "value": location}] if location else [],
                "cookies": [],
                "content": {"size": len(body), "mimeType": "text/html", "text": body},
                "redirectURL": "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 1, "receive": 1},
        }

    return [
        entry("POST", "https://app.test/Login.aspx?", 302,
              params=[("username", "someone"), ("password", "secret-value")],
              location="/Default.aspx?"),
        entry("GET", "https://app.test/Default.aspx?", 200, body="<p>in</p>"),
    ]


def build(raw_entries):
    raw = json.dumps({"log": {"version": "1.2", "creator": {"name": "t"},
                              "pages": [], "entries": raw_entries}}).encode()
    entries, _ = har.parse(raw)
    return entries, DependencyGraph(entries, json.loads(raw)["log"]["entries"])


def test_redirect_to_a_bare_question_mark_url_is_detected():
    entries, graph = build(_capture())
    assert "redirect" in {e.kind for e in graph.edges_of(1).get(0, [])}
    spine, root = graph.spine(1)
    assert spine == [0, 1] and root == "credentials submitted"


def test_it_still_works_where_urljoin_drops_the_empty_query(monkeypatch):
    """The 3.12 behaviour that broke this. Same capture, same answer."""
    monkeypatch.setattr(har.urllib.parse, "urljoin", old_urljoin)
    entries, graph = build(_capture())
    assert "redirect" in {e.kind for e in graph.edges_of(1).get(0, [])}, (
        "the redirect edge must survive an interpreter that drops the trailing '?'"
    )
    spine, root = graph.spine(1)
    assert spine == [0, 1] and root == "credentials submitted"


def test_referer_matching_ignores_a_trailing_question_mark():
    raw_entries = _capture()
    raw_entries[1]["request"]["headers"] = [
        {"name": "Referer", "value": "https://app.test/Login.aspx"}  # no '?'
    ]
    entries, graph = build(raw_entries)
    kinds = {e.kind for e in graph.edges_of(1).get(0, [])}
    assert "referer" in kinds


def test_the_two_interpreters_agree_on_the_whole_graph(monkeypatch):
    """The property that actually matters: identical input, identical graph."""
    entries, modern = build(_capture())
    monkeypatch.setattr(har.urllib.parse, "urljoin", old_urljoin)
    entries, legacy = build(_capture())

    def shape(g):
        return sorted(
            (child, parent, e.kind)
            for child, parents in g.parents.items()
            for parent, edges in parents.items()
            for e in edges
        )

    assert shape(modern) == shape(legacy)
