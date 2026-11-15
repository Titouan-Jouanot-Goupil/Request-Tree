"""Dependency graph, spine selection and the traps found while building this.

Every assertion about the real capture is reproduced on a synthetic fixture so
the suite runs without the private HAR.
"""
import pytest

from app import har
from app.graph import MANDATORY, SPINE_RANK, DependencyGraph, build_view


def kinds_between(graph, child, parent):
    return {e.kind for e in graph.edges_of(child).get(parent, [])}


def all_kinds(graph):
    return {e.kind for parents in graph.parents.values() for es in parents.values() for e in es}


# --------------------------------------------------------------- flow coverage


def test_oauth_pkce_chain_anchors_at_credentials_not_the_token_exchange(load, find):
    """No cookies anywhere: the chain is held together by code and bearer token.

    Regression: the walk used to stop at the first auth seed it met, which for
    OAuth is the token exchange -- skipping the credential POST that produced
    the code it spends.
    """
    entries, graph, _ = load("oauth.har")
    target = find(entries, "/v1/orders")
    view = build_view(graph, target)

    assert view["rootLabel"] == "credentials submitted"
    assert view["steps"][0]["role"] == "credentials"
    assert "/authorize/submit" in view["steps"][0]["url"]
    assert view["spine"][-1] == target

    urls = [s["url"] for s in view["steps"]]
    assert any("/oauth/token" in u for u in urls), "token exchange must be on the spine"
    # the bearer token is traced from the JSON response that minted it
    token_edge = [
        e for e in view["edges"]
        if e["kind"] == "token" and "Authorization" in e["why"]
    ]
    assert token_edge, "Authorization header should be traced to its producer"


def test_form_login_chain_carries_cookie_and_csrf_edges(load, find):
    entries, graph, _ = load("form.har")
    target = find(entries, "/api/orders")
    view = build_view(graph, target)

    assert view["rootLabel"] == "credentials submitted"
    whys = [r["why"] for s in view["steps"] for r in s["reasons"]]
    assert any("Set-Cookie sid" in w for w in whys)
    assert any("X-CSRF-Token" in w for w in whys)


def test_capture_without_any_auth_falls_back_to_document_navigation(load, find):
    entries, graph, _ = load("plain.har")
    view = build_view(graph, find(entries, "/post/42"))
    assert view["rootLabel"] == "document navigation"
    assert view["spine"][0] == 0


def test_chrome_initiator_is_used_when_present(load, find):
    entries, graph, _ = load("chrome.har")
    view = build_view(graph, find(entries, "/api/session"))
    assert "initiator" in all_kinds(graph)
    # bundle.js initiated the xhr, and the document initiated bundle.js
    assert view["spine"] == [0, 1, 2]


# -------------------------------------------------------------------- the traps


def test_spine_is_not_a_shortest_path(load, find):
    """Trap: a long-lived session cookie is a weight-1 edge from an early
    request straight to a late one. Shortest-path takes it and reports a 2-hop
    chain, hiding the entire SSO flow. On the real capture this collapsed 13
    hops to 2."""
    entries, graph, _ = load("saml.har")
    target = find(entries, "/portal/Agenda.aspx")

    # The shortcut really is in the graph: entry 0 set a cookie the target still
    # sends, so one weight-1 edge spans the whole capture.
    assert "cookie" in kinds_between(graph, target, 0), "fixture lost its shortcut"

    # ...but the spine must still walk the real chain.
    view = build_view(graph, target)
    assert len(view["spine"]) >= 6, f"spine collapsed to {view['spine']}"
    assert view["rootLabel"] == "credentials submitted"
    assert "/cas/login" in view["steps"][0]["url"]


def test_saml_response_edge_survives_an_aborted_empty_mime_response(load, find):
    """Trap: the response carrying the SAMLResponse is an aborted request with an
    empty mimeType. Gating bodies on a textual mime deleted this edge, and with
    it the link between the IdP and the application."""
    entries, graph, _ = load("saml.har")
    poster = find(entries, "/portal/Login.aspx")
    producer = next(i for i, e in enumerate(entries) if e.aborted)
    assert "token" in kinds_between(graph, poster, producer)
    why = [e.why for e in graph.edges_of(poster)[producer] if e.kind == "token"]
    assert any("SAMLResponse" in w for w in why)


def test_rotated_cookie_resolves_to_its_latest_setter(load, find):
    """A session cookie re-issued mid-flow must point at the response that
    re-issued it, not at the first one that ever set that name."""
    entries, graph, _ = load("saml.har")
    rotator = find(entries, "/portal/Login.aspx")       # re-issues ASPSESSION
    consumer = find(entries, "/portal/Agenda.aspx")

    # Scoped to ASPSESSION: entry 0 is a legitimate setter of a *different*
    # cookie this request also carries, so it must not be excluded wholesale.
    aspsession_setters = {
        parent
        for parent, es in graph.edges_of(consumer).items()
        for e in es
        if e.kind == "cookie" and "ASPSESSION" in e.why
    }
    assert aspsession_setters == {rotator}, "must credit only the latest setter"
    assert 0 not in aspsession_setters, "must not credit the superseded early setter"


def test_cookie_name_fallback_fires_when_the_value_changed(load):
    """Same cookie name, different value: still a dependency, flagged weaker."""
    entries, graph, _ = load("saml.har")
    assert "cookie-name" in all_kinds(graph)


def test_token_producer_is_the_nearest_earlier_response(load):
    """Not the earliest. The value was handed over by the response just before,
    not by a page hundreds of requests back."""
    entries, graph, _ = load("saml.har")
    consumer = next(i for i, e in enumerate(entries) if "Authn/External" in e.url)
    parents = [p for p, es in graph.edges_of(consumer).items()
               if any(e.kind == "token" for e in es)]
    assert parents == [max(parents)]
    assert max(parents) == consumer - 1


# ---------------------------------------------------------------- graph shapes


def test_edges_only_ever_point_backwards(load):
    for name in ("oauth.har", "form.har", "plain.har", "saml.har", "chrome.har"):
        entries, graph, _ = load(name)
        for child, parents in graph.parents.items():
            for parent in parents:
                assert parent < child, f"{name}: edge {parent}->{child} is not causal"


def test_required_set_contains_the_spine_and_its_mandatory_deps(load, find):
    entries, graph, _ = load("saml.har")
    view = build_view(graph, find(entries, "/portal/Agenda.aspx"))
    assert set(view["spine"]) <= set(view["requiredSet"])
    assert set(view["requiredSet"]) <= set(view["ancestors"])


def test_mandatory_only_view_drops_weak_edges(load, find):
    entries, graph, _ = load("form.har")
    target = find(entries, "/api/orders")
    full = build_view(graph, target)
    strict = build_view(graph, target, mandatory_only=True)
    assert any(not e["mandatory"] for e in full["edges"])
    assert all(e["mandatory"] for e in strict["edges"])
    assert all(e["kind"] in MANDATORY for e in strict["edges"])


def test_layout_never_places_a_child_above_its_parent(load, find):
    entries, graph, _ = load("saml.har")
    view = build_view(graph, find(entries, "/portal/Agenda.aspx"))
    layer = {n["id"]: n["layer"] for n in view["nodes"]}
    for edge in view["edges"]:
        assert layer[edge["from"]] < layer[edge["to"]]


def test_every_edge_kind_has_a_weight_and_a_spine_rank():
    from app.graph import WEIGHTS
    assert set(WEIGHTS) == set(SPINE_RANK)
    assert MANDATORY <= set(WEIGHTS)


def test_target_with_no_ancestors_still_returns_a_view(load):
    entries, graph, _ = load("plain.har")
    view = build_view(graph, 0)
    assert view["spine"] == [0]
    assert view["stats"]["ancestors"] == 1


def test_selecting_every_entry_never_raises(load):
    """The UI lets you click any row, including images and aborted requests."""
    for name in ("oauth.har", "form.har", "plain.har", "saml.har", "chrome.har"):
        entries, graph, _ = load(name)
        for i in range(len(entries)):
            view = build_view(graph, i)
            assert view["spine"][-1] == i


# ------------------------------------------- the chain must find the sign-in


def auth_seeds(graph):
    return {seed.index for seed in graph.seeds if seed.is_auth}


@pytest.mark.parametrize(
    "name", ["saml.har", "oauth.har", "form.har", "plain.har", "chrome.har"]
)
def test_a_reachable_login_is_always_on_the_chain(load, name):
    """If the capture contains the sign-in and the target depends on it, the
    chain has to go through it.

    Walking only the strongest edge at each fork does not guarantee this: a
    redirect outranks the token edge carrying a ticket back to the credential
    POST, and the redirect's branch can dead-end at the first page load. The
    login is then in the graph but missing from the chain, and the replay script
    correctly but uselessly reports that it cannot authenticate.
    """
    entries, graph, _ = load(name)
    auth = auth_seeds(graph)
    for target in range(len(entries)):
        reachable = {i for i in auth if i in graph.ancestors(target)} - {target}
        if not reachable:
            continue
        spine, _ = graph.spine(target)
        assert set(spine) & auth, (
            f"{name} #{target}: chain {spine} skips the login(s) {sorted(reachable)}"
        )


def test_a_weaker_edge_wins_when_it_is_the_one_explaining_the_login(load):
    """The specific shape that was getting it wrong."""
    entries, graph, _ = load("oauth.har")
    target = next(i for i, e in enumerate(entries) if "/v1/orders" in e.url)
    spine, label = graph.spine(target)
    assert label == "credentials submitted"
    assert spine[0] in auth_seeds(graph)


def test_startsatlogin_reports_the_truth(load):
    from app.graph import build_view

    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    view = build_view(graph, target)
    assert view["startsAtLogin"] is True

    # a capture with no sign-in at all must say so rather than claim one
    entries, graph, _ = load("plain.har")
    view = build_view(graph, len(entries) - 1)
    assert view["startsAtLogin"] is False


def _json_entry(method, url, status, *, body="", post=None, resp=None):
    return {
        "startedDateTime": "2026-10-20T10:00:00.000+02:00", "time": 5,
        "request": {
            "method": method, "url": url, "httpVersion": "HTTP/1.1",
            "headers": [{"name": "Content-Type", "value": "application/json"}] if post else [],
            "cookies": [], "queryString": [], "headersSize": -1, "bodySize": -1,
            **({"postData": {"mimeType": "application/json", "text": post}} if post else {}),
        },
        "response": {
            "status": status, "statusText": "", "httpVersion": "HTTP/1.1",
            "headers": list(resp or []), "cookies": [],
            "content": {"size": len(body), "mimeType": "application/json", "text": body},
            "redirectURL": "", "headersSize": -1, "bodySize": -1,
        },
        "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
    }


def _capture(entries):
    import json as _json

    raw = _json.dumps(
        {"log": {"version": "1.2", "creator": {"name": "synthetic"},
                 "pages": [], "entries": entries}}
    ).encode()
    parsed, _ = har.parse(raw)
    return parsed, DependencyGraph(parsed, _json.loads(raw)["log"]["entries"])


#: Long and varied enough to pass the token filter.
MINTED = "0e7afd2a188cf11162498fb43449228ec76d4996d2540829a"


def test_a_value_the_page_minted_links_the_requests_that_share_it():
    """The dependency that no response can explain.

    An app signs in, encrypts the result in the browser under an id it generated
    itself, stores it, and reads it back. The store and the load share that id
    and nothing else, and no response anywhere contains it -- so searching
    responses for a producer finds nothing, and the load looks like it depends on
    whatever page happened to refer it. A replay built on that asks the server to
    load a record it was never given.
    """
    entries, graph = _capture([
        _json_entry("GET", "https://app.test/page", 200, body="<html></html>"),
        _json_entry("POST", "https://app.test/api/store", 200,
                    post='{"session_id":"%s","ciphertext":"abcdefghijklmnop"}' % MINTED,
                    body='{"status":"ok"}'),
        _json_entry("POST", "https://app.test/api/load", 200,
                    post='{"session_id":"%s"}' % MINTED,
                    body='{"ciphertext":"abcdefghijklmnop"}'),
    ])
    edges = graph.edges_of(2).get(1, [])
    assert [e.kind for e in edges] == ["client-value"]
    assert "session_id" in edges[0].why and "minted by the page" in edges[0].why
    assert edges[0].meta["source"] == "client"

    # It is mandatory, so the store is pulled into what a replay must run.
    spine, _ = graph.spine(2)
    assert spine == [1, 2], spine
    assert sorted(graph.required_set(spine)) == [1, 2]


def test_a_value_a_response_produced_is_not_called_client_minted():
    """The new kind is a fallback, and must not shadow real provenance."""
    token = "ST-fresh-7c4d2e8f0611a9b3c5d7"
    entries, graph = _capture([
        _json_entry("POST", "https://app.test/api/login", 200,
                    post='{"u":"a"}', body='{"ticket":"%s"}' % token),
        _json_entry("GET", f"https://app.test/api/me?ticket={token}", 200, body="{}"),
        _json_entry("GET", f"https://app.test/api/other?ticket={token}", 200, body="{}"),
    ])
    # Both consumers trace to the response that issued the ticket, not to each
    # other -- even though they do both send the same value.
    assert [e.kind for e in graph.edges_of(1).get(0, [])] == ["token"]
    assert [e.kind for e in graph.edges_of(2).get(0, [])] == ["token"]
    assert "client-value" not in [
        e.kind for edges in graph.edges_of(2).values() for e in edges
    ]


def test_a_shared_credential_is_never_a_client_minted_dependency():
    """Two sign-ins using the same password say nothing about one needing the other.

    This matters beyond tidiness. A client-minted value is emitted into the
    replay script as a variable defaulting to the captured value, so treating a
    password as one would put it straight back into the file the script's own
    header calls shareable.
    """
    secret = "hunter2-ZZ-9f3a1b7c4d"
    entries, graph = _capture([
        _json_entry("POST", "https://app.test/login", 401,
                    post='{"username":"alice-at-example","password":"%s"}' % secret,
                    body='{"error":"retry"}'),
        _json_entry("POST", "https://app.test/login", 200,
                    post='{"username":"alice-at-example","password":"%s"}' % secret,
                    body='{"ok":true}'),
    ])
    kinds = [e.kind for edges in graph.edges_of(1).values() for e in edges]
    assert "client-value" not in kinds, kinds


def test_the_new_kind_adds_no_edges_to_the_other_flows(load, find):
    """It is a fallback for what nothing else explains, so it must stay quiet.

    Measured across every topology the suite has fixtures for: a fallback that
    fires on ordinary captures would inflate every required set with edges that
    are not dependencies at all.
    """
    for name in ("saml.har", "oauth.har", "form.har", "plain.har", "chrome.har"):
        _, graph, _ = load(name)
        found = [
            (child, parent, edge.why)
            for child in range(len(graph.entries))
            for parent, edges in graph.edges_of(child).items()
            for edge in edges
            if edge.kind == "client-value"
        ]
        assert found == [], f"{name}: {found}"


def _portal_capture(*, page_says: str, request_sends: str = "groupe=843") -> list:
    """A portal page naming the account's group, then a request sending it."""
    return [
        _json_entry("GET", "https://portal.test/Bandeau.aspx", 200,
                    body=f"<script>{page_says}</script>"),
        _json_entry("GET", f"https://portal.test/mainMenu.html?{request_sends}", 200,
                    body="<html>menu</html>"),
    ]


def _query_capture(entries):
    """Like _capture, but fills queryString from each URL as browsers do."""
    import urllib.parse as up

    for entry in entries:
        query = up.urlsplit(entry["request"]["url"]).query
        entry["request"]["queryString"] = [
            {"name": k, "value": v} for k, v in up.parse_qsl(query, keep_blank_values=True)
        ]
    return _capture(entries)


def test_a_short_id_is_traced_by_the_name_the_page_gives_it():
    """`groupe=843` comes from `var IdGroupe = 843;` -- the account's own group.

    Too short to trace by value, and it matters as much as any token: replaying
    the captured one asks for somebody else's group.
    """
    _, graph = _query_capture(_portal_capture(page_says="var IdGroupe = 843;"))
    edges = graph.edges_of(1).get(0, [])
    assert [e.kind for e in edges] == ["token"]
    assert edges[0].meta["source_name"] == "IdGroupe"
    assert "843" not in edges[0].why, "the value would leak into script comments"


def test_a_short_value_merely_appearing_is_not_a_dependency():
    """"843" turns up everywhere; only a related name assigning it counts."""
    for page in ("<p>Room 843, building B</p>", "var pageSize = 843;", "x = 18435;"):
        _, graph = _query_capture(_portal_capture(page_says=page))
        assert graph.edges_of(1).get(0, []) == [], page


def test_words_are_not_short_ids():
    """`submit`, `true`, `Accept` are values, not identifiers to trace."""
    _, graph = _query_capture(_portal_capture(
        page_says="var proceed = 'submit';", request_sends="proceed=submit",
    ))
    assert graph.edges_of(1).get(0, []) == []
