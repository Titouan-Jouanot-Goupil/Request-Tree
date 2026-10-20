"""Regression tests against the real capture, when it is present.

The capture is not vendored: it holds live credentials. These tests read it from
the project root and skip when it is absent, so CI stays green without it.
"""
import copy
import json
import time
from pathlib import Path

import pytest

from app import har
from app.graph import DependencyGraph, build_view

#: The capture lives in the project root, deliberately outside fixtures.
REAL_HAR = next(
    iter(sorted(Path(__file__).resolve().parents[2].glob("*.har"))), None
)

pytestmark = pytest.mark.skipif(
    REAL_HAR is None, reason="no real capture in the project root"
)


@pytest.fixture(scope="module")
def real():
    raw = REAL_HAR.read_bytes()
    entries, meta = har.parse(raw)
    raw_entries = json.loads(raw.decode("utf-8-sig", "replace"))["log"]["entries"]
    return entries, DependencyGraph(entries, raw_entries), meta


def test_capture_parses_as_expected(real):
    entries, _, meta = real
    assert meta["creator"] == "Firefox"
    assert len(entries) > 300
    assert any(e.aborted for e in entries), "status-0 entries must be kept"


def test_sso_chain_from_credentials_to_the_final_request(real):
    """The whole point of the tool, on the capture it was built for."""
    entries, graph, _ = real
    target = next(
        i for i, e in enumerate(entries) if "/Eplug/Agenda/Agenda.asp" in e.url
    )
    view = build_view(graph, target)

    assert view["rootLabel"] == "credentials submitted"
    assert "cas.imtbs-tsp.eu/cas/login" in view["steps"][0]["url"]
    assert view["spine"][-1] == target

    # Not a shortest path: a session cookie set early offers a 1-hop shortcut to
    # the target, and taking it would hide the entire SSO flow.
    assert len(view["spine"]) >= 10, f"spine collapsed to {len(view['spine'])} hops"

    whys = [r["why"] for s in view["steps"] for r in s["reasons"]]
    assert any("shib_idp_session" in w for w in whys), "IdP session cookie grant"
    assert any("SAMLResponse" in w for w in whys), "SAML assertion hand-off"
    assert any("ticket" in w for w in whys), "CAS service ticket"


def test_the_saml_assertion_comes_from_an_aborted_response(real):
    """The response carrying the SAMLResponse has status 0 and an empty mimeType.
    Filtering bodies by mime type deletes the single most important edge."""
    entries, graph, _ = real
    poster = next(
        i for i, e in enumerate(entries)
        if e.method == "POST" and any(p["name"] == "SAMLResponse" for p in e.postParams)
    )
    producers = [
        parent for parent, edges in graph.edges_of(poster).items()
        if any(e.kind == "token" and "SAMLResponse" in e.why for e in edges)
    ]
    assert producers, "SAMLResponse must be traced to the response that minted it"
    assert entries[producers[0]].aborted
    assert entries[producers[0]].mimeType == ""


def test_every_entry_can_be_selected_without_error(real):
    entries, graph, _ = real
    for i in range(len(entries)):
        view = build_view(graph, i)
        assert view["spine"][-1] == i


def test_ancestor_sets_stay_small_enough_to_draw(real):
    entries, graph, _ = real
    sizes = [len(graph.ancestors(i)) for i in range(len(entries))]
    assert max(sizes) < 120, "tree would be unreadable; revisit edge heuristics"


def test_analysis_is_fast_enough(real):
    entries, _, _ = real
    raw_entries = json.loads(REAL_HAR.read_bytes().decode("utf-8-sig", "replace"))["log"]["entries"]
    started = time.time()
    DependencyGraph(entries, raw_entries)
    assert time.time() - started < 2.0


def test_ten_times_the_capture_still_analyses_in_reasonable_time(real):
    """Guards the bounded lookback: without it this grows quadratically."""
    entries, _, _ = real
    raw_entries = json.loads(REAL_HAR.read_bytes().decode("utf-8-sig", "replace"))["log"]["entries"]
    big_raw = [copy.deepcopy(e) for _ in range(10) for e in raw_entries]
    big_entries, _ = har.parse(json.dumps({"log": {"entries": big_raw}}).encode())
    started = time.time()
    DependencyGraph(big_entries, big_raw)
    elapsed = time.time() - started
    assert elapsed < 20.0, f"{len(big_entries)} entries took {elapsed:.1f}s"


def test_degrading_the_capture_never_breaks_analysis(real):
    """Bodies stripped and Referer stripped: fewer edges, still a usable chain."""
    entries, _, _ = real
    raw_entries = json.loads(REAL_HAR.read_bytes().decode("utf-8-sig", "replace"))["log"]["entries"]
    target = next(i for i, e in enumerate(entries) if "/Eplug/Agenda/Agenda.asp" in e.url)

    for label, mutate in (
        ("no bodies", lambda e: e["response"]["content"].pop("text", None)),
        ("no referer", lambda e: e["request"].__setitem__(
            "headers",
            [h for h in e["request"].get("headers", []) if h["name"].lower() != "referer"],
        )),
    ):
        mutated = copy.deepcopy(raw_entries)
        for entry in mutated:
            mutate(entry)
        parsed, _ = har.parse(json.dumps({"log": {"entries": mutated}}).encode())
        view = build_view(DependencyGraph(parsed, mutated), target)
        assert view["spine"][-1] == target, f"{label}: lost the target"
