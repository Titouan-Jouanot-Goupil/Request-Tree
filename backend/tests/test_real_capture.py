"""Regression tests against the real capture, when it is present.

The capture is not vendored: it holds live credentials. These tests read it from
``captures/`` and skip when it is absent, so CI stays green without it.
"""
import copy
import json
import time
from pathlib import Path

import pytest

from app import har, replay
from app.graph import DependencyGraph, build_view
from conftest import capture_of_host

#: Everything here asserts facts about one specific capture -- the CAS ->
#: Shibboleth -> ASP.NET flow -- so it has to ask for that one by name rather
#: than take whichever capture happens to sort first. With several captures
#: present, the alternative is this file quietly testing the wrong one.
REAL_HAR = capture_of_host("cas.imtbs-tsp.eu")

pytestmark = pytest.mark.skipif(
    REAL_HAR is None, reason="no capture of the CAS/Shibboleth flow in captures/"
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


def test_the_saml_assertion_is_traced_to_the_response_that_minted_it(real):
    """In some captures the response carrying the SAMLResponse is aborted --
    status 0, empty mimeType -- and filtering bodies by mime type then deletes
    the single most important edge. Other captures record it as a plain 200.
    Either way it must be traced; the aborted shape itself is pinned by
    test_graph.py::test_saml_response_edge_survives_an_aborted_empty_mime_response."""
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


def test_no_target_loses_a_login_that_is_in_the_capture(real):
    """This capture contains two sign-ins; any request that depends on one must
    have it on its chain, or the replay script cannot authenticate."""
    entries, graph, _ = real
    auth = {seed.index for seed in graph.seeds if seed.is_auth}
    assert len(auth) >= 2, "the capture is expected to contain the CAS logins"

    skipped = []
    for target in range(len(entries)):
        reachable = {i for i in auth if i in graph.ancestors(target)} - {target}
        if not reachable:
            continue
        spine, _ = graph.spine(target)
        if not set(spine) & auth:
            skipped.append(target)
    assert skipped == [], f"{len(skipped)} targets lose the login, e.g. {skipped[:5]}"


def test_a_ticket_consumer_is_traced_back_to_the_credential_post(real):
    """#143 asks CAS for a ticket; the chain must reach the POST that signed in,
    not stop at the first page load."""
    entries, graph, _ = real
    target = next(
        i for i, e in enumerate(entries)
        if e.url.startswith("https://cas.imtbs-tsp.eu/cas/login") and e.method == "GET"
    )
    spine, label = graph.spine(target)
    assert label == "credentials submitted"
    assert entries[spine[0]].method == "POST"
    assert "cas" in entries[spine[0]].host


def test_the_generated_script_never_reads_a_variable_before_setting_it(real):
    """The capture where this actually went wrong.

    A return URL travels the whole SSO flow: it is in the requests of steps 1, 5
    and 10, and the chain re-extracts it from step 7's response. Substituting it
    wherever it appeared put `${REFURL}` into step 1, six steps before the line
    that assigns it -- and the script runs under `set -u`, so it aborted there,
    before making a single request or printing a single line. The report said
    "0 of 34 steps reported a status", which is true and almost useless.

    Every target, because which value is extracted where depends on the target.
    """
    from tests.test_replay import _first_use_before_assignment

    entries, graph, _ = real
    target = next(i for i, e in enumerate(entries) if e.path == "/Eplug/Agenda/Agenda.asp")
    spine, _ = graph.spine(target)
    script = replay.as_curl_script(
        graph, sorted(graph.required_set(spine)), target, chain=spine
    )
    assert _first_use_before_assignment(script) == []

    # Cheap enough to sweep the whole capture for the same shape elsewhere.
    broken = []
    for other in range(0, len(entries), 7):
        spine, _ = graph.spine(other)
        text = replay.as_curl_script(
            graph, sorted(graph.required_set(spine)), other, chain=spine
        )
        found = _first_use_before_assignment(text)
        if found:
            broken.append((other, found[:2]))
    assert broken == [], broken


def _session_bound_values(graph, steps) -> set[str]:
    """Every value in these steps that belongs to the capturing session.

    Request values the engine considers distinctive, minus credentials (handled
    separately) and minus fixed names; plus what responses handed out -- Set-Cookie
    values and the query or matrix parameters of a redirect Location.
    """
    import re as regex

    from app.provenance import token_candidates

    found: set[str] = set()
    for node in steps:
        entry = graph.entries[node]
        for _, name, value, _ in token_candidates(entry):
            if not replay._is_credential(name) and not replay._is_fixed_value(value):
                found.add(value[:40])
        for header in entry.respHeaders:
            name = header["name"].lower()
            if name == "location":
                for value in regex.findall(r"[;?&][A-Za-z_]+=([^&;#]+)", header["value"]):
                    if len(value) >= 4 and not replay._is_fixed_value(value):
                        found.add(value[:40])
            elif name == "set-cookie":
                value = header["value"].split(";")[0].partition("=")[2]
                if len(value) >= 8:
                    found.add(value[:40])
        # Short ids the engine traced by name -- an account's group number. Too
        # short for the token scan, which is exactly how one slipped through once.
        for edges in graph.edges_of(node).values():
            for edge in edges:
                if edge.meta and edge.meta.get("source_name"):
                    found.add(edge.meta["value"])
    return found


def _declared_as_captured(script: str) -> set[str]:
    """Fields the script's header owns up to sending as captured."""
    import re as regex

    return set(regex.findall(r'^#\s+step \d+: \w+ "([^"]+)"', script, regex.M))


def _capture_requesting(host: str, path_prefix: str):
    """The capture that actually *requested* this page, parsed.

    Not a byte search: a capture that merely mentions a host -- in a menu, in a
    redirect it never followed -- is not a capture of that workflow.
    """
    from conftest import real_captures

    needle = host.encode()
    for capture in real_captures():
        raw = capture.read_bytes()
        if needle not in raw:
            continue
        entries, _ = har.parse(raw)
        for index, entry in enumerate(entries):
            if (entry.host == host and entry.path.startswith(path_prefix)
                    and entry.method == "GET" and entry.status == 200):
                hits = [
                    i for i, e in enumerate(entries)
                    if e.host == host and e.path.startswith(path_prefix)
                    and e.method == "GET" and e.status == 200
                ]
                raw_entries = json.loads(raw.decode("utf-8-sig", "replace"))["log"]["entries"]
                return entries, DependencyGraph(entries, raw_entries), hits[-1]
    return None


@pytest.mark.parametrize("host, path", [
    ("si-etudiants.imtbs-tsp.eu", "/Eplug/Agenda/Agenda.asp"),
    ("tomcatprod9.imtbs-tsp.eu", "/dossier-pedagogique/MesNotes"),
])
def test_no_session_bound_value_from_the_capture_reaches_the_script(host, path):
    """A script must work for someone else, and next month.

    Found on a real capture: a `;jsessionid=` in a redirect target, Spring
    Webflow flow ids in URLs and Referers, and tickets, CSRF tokens and a signed
    SAML assertion sitting in fallbacks. Every one of those worked once, for the
    person who made the capture.
    """
    import re as regex

    found = _capture_requesting(host, path)
    if found is None:
        pytest.skip(f"no capture in captures/ requests {host}{path}")
    entries, graph, target = found
    spine, _ = graph.spine(target)
    steps = sorted(graph.required_set(spine))
    script = replay.as_curl_script(graph, steps, target, chain=spine)

    declared = _declared_as_captured(script)
    leaked = []
    for value in _session_bound_values(graph, steps):
        for line in script.splitlines():
            if not regex.search(r"(?<![A-Za-z0-9])" + regex.escape(value) + r"(?![A-Za-z0-9])", line):
                continue
            # Declared openly in the header is the one honest way left to send
            # a value nothing in the capture produced.
            field = regex.search(r'([\w.-]+)=' + regex.escape(value), line)
            if field and field.group(1) in declared:
                continue
            leaked.append(f"{value[:24]}… in: {line.strip()[:70]}")
            break
    assert leaked == [], "\n".join(leaked)
