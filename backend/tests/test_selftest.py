"""The instance's check on itself.

Its value is entirely in failing when the code is old, so that is what gets
tested: each check is re-run against a deliberately regressed engine.
"""
import base64

import pytest

from app import har, selftest


def test_a_current_instance_passes_every_check():
    report = selftest.run()
    assert report["ok"] is True, report
    assert set(report["checks"]) == {
        "scansBodiesWithoutAMimeType",
        "chainReachesTheLogin",
        "tracesTokensAcrossRedirects",
        "matchesUrlsWithAnEmptyQuery",
    }
    assert all(report["checks"].values())


def test_the_body_check_fails_on_the_original_mime_gating(monkeypatch):
    """The regression that hid whole auth flows: gating every response body on a
    textual mime type drops aborted responses, which is where SAML assertions
    tend to live."""

    def gated(entry):
        content = entry.get("response", {}).get("content") or {}
        text = content.get("text")
        if not text or not har.TEXTUAL_MIME.search(content.get("mimeType") or ""):
            return ""
        if content.get("encoding") == "base64":
            return base64.b64decode(text).decode("utf-8", "replace")
        return text

    monkeypatch.setattr(har, "body_text", gated)
    report = selftest.run()
    assert report["ok"] is False
    assert report["checks"]["scansBodiesWithoutAMimeType"] is False


def test_the_login_check_fails_when_the_walk_ignores_reachability(monkeypatch):
    """The other regression: picking the strongest edge at every fork loses the
    sign-in when a weaker edge was the one explaining it."""
    from app import graph as graph_module

    monkeypatch.setattr(
        graph_module.DependencyGraph, "nodes_reaching_auth", lambda self: set()
    )
    report = selftest.run()
    assert report["checks"]["chainReachesTheLogin"] is False


def test_a_broken_engine_reports_rather_than_raising(monkeypatch):
    monkeypatch.setattr(har, "parse", lambda raw: (_ for _ in ()).throw(RuntimeError("boom")))
    report = selftest.run()
    assert report["ok"] is False
    assert "boom" in report["error"]


def test_the_fixture_needs_no_network_or_disk():
    """It has to run inside a container that has never seen a capture."""
    report = selftest.run()
    assert report["ok"] is True


def test_the_url_check_fails_where_urljoin_drops_the_empty_query(monkeypatch):
    """The difference between Python 3.12 and 3.14 that produced two different
    trees from one capture. A stale-looking instance was actually a correct
    build on a different interpreter."""
    import urllib.parse

    real = urllib.parse.urljoin

    def legacy(base, url):
        return urllib.parse.urlunsplit(urllib.parse.urlsplit(real(base, url)))

    monkeypatch.setattr(har, "normalize_url", lambda url: url)  # undo the fix
    monkeypatch.setattr(urllib.parse, "urljoin", legacy)
    report = selftest.run()
    assert report["checks"]["matchesUrlsWithAnEmptyQuery"] is False
