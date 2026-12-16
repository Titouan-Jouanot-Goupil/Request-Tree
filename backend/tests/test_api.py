"""API surface, persistence and the degraded captures we have to tolerate."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import sign_in

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A fresh app whose data volume is a temp directory."""
    from app import config, store

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    store._cache.clear()
    from app import main

    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    with TestClient(main.app) as c:
        sign_in(c)
        yield c


def upload(client, name="saml.har", payload=None):
    data = payload if payload is not None else (FIXTURES / name).read_bytes()
    response = client.post("/api/sessions", files={"file": (name, data, "application/json")})
    assert response.status_code == 201, response.text
    return response.json()


def test_health_reports_a_build_fingerprint(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    # Lets you tell whether a container is running the image you think it is.
    assert len(body["build"]) == 12 and body["build"].isalnum()


def test_the_shell_is_never_cached(client, monkeypatch, tmp_path):
    """A cached index.html names an old hashed bundle, pinning a stale build
    even after the image is rebuilt."""
    from app import main

    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>x</title>")
    monkeypatch.setattr(main, "STATIC_DIR", static)

    response = client.get("/")
    if response.status_code == 404:
        pytest.skip("frontend not built in this checkout")
    assert "no-store" in response.headers.get("cache-control", "")


def test_upload_then_fetch_timeline_and_graph(client):
    meta = upload(client)
    assert meta["entryCount"] == 11
    assert meta["creator"] == "synthetic"

    detail = client.get(f"/api/sessions/{meta['id']}").json()
    assert len(detail["entries"]) == 11
    # the timeline payload must stay slim: no headers, no bodies
    assert "reqHeaders" not in detail["entries"][0]
    assert "bodyPreview" not in detail["entries"][0]

    target = next(e["id"] for e in detail["entries"] if "Agenda.aspx" in e["url"])
    graph = client.get(f"/api/sessions/{meta['id']}/graph", params={"target": target}).json()
    assert graph["rootLabel"] == "credentials submitted"
    assert graph["spine"][-1] == target
    assert len(graph["spine"]) >= 6


def test_entry_detail_exposes_headers_and_both_edge_directions(client):
    meta = upload(client)
    detail = client.get(f"/api/sessions/{meta['id']}/entries/0").json()
    assert detail["method"] == "GET"
    assert "respHeaders" in detail and "bodyPreview" in detail
    assert isinstance(detail["dependsOn"], list)
    assert isinstance(detail["dependents"], list)
    assert detail["dependents"], "entry 0 sets cookies that later requests carry"


def test_sessions_persist_and_can_be_listed_and_deleted(client):
    first = upload(client, "form.har")
    second = upload(client, "oauth.har")
    listing = client.get("/api/sessions").json()
    assert [s["id"] for s in listing] == [second["id"], first["id"]]  # newest first

    assert client.delete(f"/api/sessions/{first['id']}").status_code == 204
    assert [s["id"] for s in client.get("/api/sessions").json()] == [second["id"]]
    assert client.get(f"/api/sessions/{first['id']}").status_code == 404


def test_uploading_a_second_har_does_not_disturb_the_first(client):
    """Uploads are runtime data: a new capture never invalidates an existing one
    and never requires a rebuild or restart."""
    first = upload(client, "form.har")
    second = upload(client, "saml.har")
    assert first["id"] != second["id"]
    for meta, expected in ((first, 7), (second, 11)):
        assert client.get(f"/api/sessions/{meta['id']}").json()["meta"]["entryCount"] == expected


def test_curl_export_runs_the_chain_and_its_dependencies(client):
    meta = upload(client)
    detail = client.get(f"/api/sessions/{meta['id']}").json()
    target = next(e["id"] for e in detail["entries"] if "Agenda.aspx" in e["url"])
    script = client.get(f"/api/sessions/{meta['id']}/path.sh", params={"target": target}).text
    graph = client.get(
        f"/api/sessions/{meta['id']}/graph", params={"target": target}
    ).json()

    assert script.startswith("#!/usr/bin/env bash")
    assert "cas/login" in script and "Agenda.aspx" in script
    # One curl invocation per required request, so every token a step spends is
    # produced by a request the script actually performs.
    assert script.count("\ncurl \\\n") == len(graph["requiredSet"])
    for step in range(1, len(graph["requiredSet"]) + 1):
        assert f"--- step {step}/" in script


# ------------------------------------------------------------ degraded captures


def _stripped(name, mutate):
    doc = json.loads((FIXTURES / name).read_text())
    for entry in doc["log"]["entries"]:
        mutate(entry)
    return json.dumps(doc).encode()


def test_capture_without_response_bodies_still_analyses_and_is_flagged(client):
    payload = _stripped("saml.har", lambda e: e["response"]["content"].pop("text", None))
    meta = upload(client, "stripped.har", payload)
    assert meta["signals"]["responseBodies"] == 0
    assert meta["signals"]["bodiesMissing"] is True

    detail = client.get(f"/api/sessions/{meta['id']}").json()
    target = next(e["id"] for e in detail["entries"] if "Agenda.aspx" in e["url"])
    graph = client.get(f"/api/sessions/{meta['id']}/graph", params={"target": target}).json()
    assert graph["spine"][-1] == target  # degraded, but never broken


def test_capture_without_referer_headers_still_analyses(client):
    def drop_referer(entry):
        entry["request"]["headers"] = [
            h for h in entry["request"].get("headers", []) if h["name"].lower() != "referer"
        ]

    payload = _stripped("saml.har", drop_referer)
    meta = upload(client, "noreferer.har", payload)
    assert meta["signals"]["withReferer"] == 0
    detail = client.get(f"/api/sessions/{meta['id']}").json()
    target = next(e["id"] for e in detail["entries"] if "Agenda.aspx" in e["url"])
    graph = client.get(f"/api/sessions/{meta['id']}/graph", params={"target": target}).json()
    assert graph["rootLabel"] == "credentials submitted"


@pytest.mark.parametrize("payload", [b"", b"not a har", b'{"log":{"entries":[]}}'])
def test_unreadable_uploads_are_rejected_cleanly(client, payload):
    response = client.post(
        "/api/sessions", files={"file": ("bad.har", payload, "application/json")}
    )
    assert response.status_code == 400
    assert "detail" in response.json()


def test_oversized_upload_is_rejected(client, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "MAX_UPLOAD_MB", 0)
    response = client.post(
        "/api/sessions", files={"file": ("big.har", b"x" * 2048, "application/json")}
    )
    assert response.status_code == 413


def test_unknown_session_and_target_return_404(client):
    meta = upload(client, "plain.har")
    assert client.get("/api/sessions/" + "0" * 32).status_code == 404
    assert client.get("/api/sessions/not-an-id").status_code == 404
    assert client.get(
        f"/api/sessions/{meta['id']}/graph", params={"target": 9999}
    ).status_code == 404
    assert client.get(f"/api/sessions/{meta['id']}/entries/9999").status_code == 404


def test_retention_sweep_drops_old_sessions(client, monkeypatch, tmp_path):
    from app import config, store

    meta = upload(client, "plain.har")
    stale = tmp_path / meta["id"] / "meta.json"
    doc = json.loads(stale.read_text())
    doc["uploadedAt"] = 0
    stale.write_text(json.dumps(doc))

    monkeypatch.setattr(store, "SESSION_RETENTION_DAYS", 30)
    assert store.sweep() == 1
    assert store.list_sessions() == []
    _ = config


# ------------------------------------------------------------ search & export


def test_search_endpoint_filters_by_field(client):
    meta = upload(client, "saml.har")
    body = client.get(
        f"/api/sessions/{meta['id']}/search", params={"q": "body-field:SAMLResponse"}
    ).json()
    assert len(body["ids"]) == 1
    assert body["terms"] == [
        {"field": "body-field", "value": "samlresponse", "negated": False}
    ]
    # and it says where the hit was, so the UI can show why the row matched
    hit = body["matches"][str(body["ids"][0])][0]
    assert hit["field"] == "body-field"
    assert "SAMLResponse" in hit["snippet"]


def test_search_endpoint_finds_text_inside_response_bodies(client):
    """Searching a chain of characters in a body, and being told where it is."""
    meta = upload(client, "saml.har")
    body = client.get(
        f"/api/sessions/{meta['id']}/search", params={"q": "response-body:SAMLResponse"}
    ).json()
    assert body["ids"], "the response carrying the assertion must be found"
    hits = body["matches"][str(body["ids"][0])]
    assert any(h["field"] == "response-body" for h in hits)
    assert any("SAMLResponse" in h["snippet"] for h in hits)


def test_search_endpoint_reports_unknown_fields(client):
    meta = upload(client, "saml.har")
    response = client.get(
        f"/api/sessions/{meta['id']}/search", params={"q": "nope:1"}
    )
    assert response.status_code == 400
    assert "unknown field" in response.json()["detail"]


def test_search_fields_are_documented(client):
    fields = client.get("/api/search/fields").json()["fields"]
    names = {field["name"] for field in fields}
    assert {"cookie-value", "body-field", "set-cookie", "status"} <= names
    assert all(field["help"] for field in fields)


def test_subtree_har_export_scopes(client):
    meta = upload(client, "saml.har")
    detail = client.get(f"/api/sessions/{meta['id']}").json()
    target = next(e["id"] for e in detail["entries"] if "Agenda.aspx" in e["url"])
    graph = client.get(
        f"/api/sessions/{meta['id']}/graph", params={"target": target}
    ).json()

    sizes = {}
    for scope in ("chain", "required", "tree"):
        response = client.get(
            f"/api/sessions/{meta['id']}/subtree.har",
            params={"target": target, "scope": scope},
        )
        assert response.status_code == 200
        assert "attachment" in response.headers["content-disposition"]
        assert ".har" in response.headers["content-disposition"]
        log = response.json()["log"]
        sizes[scope] = len(log["entries"])
        assert log["creator"]["name"] == "request-tree"

    assert sizes["chain"] == len(graph["spine"])
    assert sizes["required"] == len(graph["requiredSet"])
    assert sizes["chain"] <= sizes["required"] <= sizes["tree"]


def test_exported_har_can_be_uploaded_back(client):
    """A round trip is the real test that the export is a valid HAR."""
    meta = upload(client, "saml.har")
    detail = client.get(f"/api/sessions/{meta['id']}").json()
    target = next(e["id"] for e in detail["entries"] if "Agenda.aspx" in e["url"])
    exported = client.get(
        f"/api/sessions/{meta['id']}/subtree.har",
        params={"target": target, "scope": "required"},
    ).content

    again = upload(client, "subtree.har", exported)
    redetail = client.get(f"/api/sessions/{again['id']}").json()
    retarget = next(e["id"] for e in redetail["entries"] if "Agenda.aspx" in e["url"])
    regraph = client.get(
        f"/api/sessions/{again['id']}/graph", params={"target": retarget}
    ).json()
    assert regraph["rootLabel"] == "credentials submitted"


def test_subtree_export_rejects_a_bad_scope(client):
    meta = upload(client, "plain.har")
    response = client.get(
        f"/api/sessions/{meta['id']}/subtree.har", params={"target": 0, "scope": "wat"}
    )
    assert response.status_code == 422


def test_diagnostics_identifies_build_file_and_result(client):
    """The three things that can differ between two instances."""
    meta = upload(client, "saml.har")
    detail = client.get(f"/api/sessions/{meta['id']}").json()
    target = next(e["id"] for e in detail["entries"] if "Agenda.aspx" in e["url"])

    body = client.get("/api/diagnostics", params={"target": target}).json()
    assert len(body["build"]) == 12
    row = next(r for r in body["sessions"] if r["id"] == meta["id"])
    assert row["sourceSha"] == meta["sourceSha"]
    assert len(row["sourceSha"]) == 16
    assert row["entryCount"] == 11
    assert row["target"]["spine"] >= 6
    assert row["target"]["root"] == "credentials submitted"
    assert "Agenda.aspx" in row["target"]["url"]


def test_diagnostics_hash_distinguishes_two_captures(client):
    """A different file is the most common reason two instances disagree."""
    first = upload(client, "saml.har")
    second = upload(client, "oauth.har")
    rows = {r["id"]: r for r in client.get("/api/diagnostics").json()["sessions"]}
    assert rows[first["id"]]["sourceSha"] != rows[second["id"]]["sourceSha"]


def test_diagnostics_survives_an_out_of_range_target(client):
    meta = upload(client, "plain.har")
    body = client.get("/api/diagnostics", params={"target": 9999}).json()
    row = next(r for r in body["sessions"] if r["id"] == meta["id"])
    assert row["target"]["error"] == "out of range"


def test_diagnostics_reports_what_the_analysis_actually_did(client):
    """When two instances agree on the file but disagree on the result, these
    counts say which part of the analysis differs."""
    meta = upload(client, "saml.har")
    body = client.get("/api/diagnostics").json()

    assert body["python"]
    assert body["config"]["tokenLookback"] > 0
    row = next(r for r in body["sessions"] if r["id"] == meta["id"])
    analysis = row["analysis"]
    assert analysis["bodiesScanned"] > 0
    assert analysis["bodyBytes"] > 0
    assert analysis["authSeeds"], "the fixture contains a credential POST"
    assert analysis["edgeKinds"]["token"] > 0
    assert analysis["edgeKinds"]["cookie"] > 0


def test_diagnostics_shows_a_body_scanning_regression(client, monkeypatch):
    """The exact failure mode that hid auth flows shows up as a body count."""
    meta = upload(client, "saml.har")
    before = next(
        r for r in client.get("/api/diagnostics").json()["sessions"]
        if r["id"] == meta["id"]
    )["analysis"]

    from app import har, store

    store._cache.clear()
    monkeypatch.setattr(
        har, "body_text",
        lambda entry: "" if not har.TEXTUAL_MIME.search(
            (entry.get("response", {}).get("content") or {}).get("mimeType") or ""
        ) else (entry["response"]["content"].get("text") or ""),
    )
    after = next(
        r for r in client.get("/api/diagnostics").json()["sessions"]
        if r["id"] == meta["id"]
    )["analysis"]

    assert after["bodiesScanned"] < before["bodiesScanned"]
    assert after["edgeKinds"].get("token", 0) < before["edgeKinds"]["token"]


def test_the_apps_own_size_limit_answers_with_json(client, monkeypatch):
    """So the UI can tell it apart from a proxy's HTML 413 and say which one
    actually rejected the upload."""
    from app import main

    monkeypatch.setattr(main, "MAX_UPLOAD_MB", 0)
    response = client.post(
        "/api/sessions", files={"file": ("big.har", b"x" * 4096, "application/json")}
    )
    assert response.status_code == 413
    assert response.headers["content-type"].startswith("application/json")
    assert "MAX_UPLOAD_MB" in response.json()["detail"]


def _capture_with_login(password: str) -> bytes:
    """One CAS sign-in, its password field holding ``password``."""
    return json.dumps({"log": {"version": "1.2", "creator": {"name": "Firefox"}, "pages": [],
        "entries": [{
            "startedDateTime": "2026-11-17T10:00:00.000+01:00", "time": 5,
            "request": {
                "method": "POST", "url": "https://cas.test/cas/login", "httpVersion": "HTTP/1.1",
                "headers": [{"name": "Content-Type", "value": "application/x-www-form-urlencoded"}],
                "cookies": [], "queryString": [], "headersSize": -1, "bodySize": -1,
                "postData": {"mimeType": "application/x-www-form-urlencoded",
                             "text": f"username=someone&password={password}",
                             "params": [{"name": "username", "value": "someone"},
                                        {"name": "password", "value": password}]},
            },
            "response": {"status": 302, "statusText": "", "httpVersion": "HTTP/1.1",
                         "headers": [], "cookies": [],
                         "content": {"size": 0, "mimeType": "text/html", "text": ""},
                         "redirectURL": "", "headersSize": -1, "bodySize": -1},
            "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
        }]}}).encode()


def test_uploading_a_capture_with_a_real_password_warns_without_showing_it(client):
    """Browsers usually scrub password fields on export. Not always.

    A real capture once arrived with the password in both of its CAS sign-ins.
    The upload has to say so -- naming the request and the field, and never the
    value, which would only put it on another screen.
    """
    secret = "S3cret-not-scrubbed-9f3a"
    created = client.post(
        "/api/sessions", files={"file": ("login.har", _capture_with_login(secret), "application/json")}
    )
    assert created.status_code == 201
    leaks = created.json()["credentialLeaks"]
    assert leaks == [{"entry": 0, "method": "POST", "host": "cas.test",
                      "path": "/cas/login", "field": "password"}]
    for response in (created, client.get("/api/sessions"),
                     client.get(f"/api/sessions/{created.json()['id']}")):
        meta = response.json()
        meta = meta["meta"] if "meta" in meta else meta
        assert secret not in json.dumps(meta)


def test_a_scrubbed_password_raises_no_warning(client):
    for placeholder in ("PLACEHOLDER_PASSWORD", "", "********", "[REDACTED]"):
        created = client.post(
            "/api/sessions",
            files={"file": ("login.har", _capture_with_login(placeholder), "application/json")},
        )
        assert created.json()["credentialLeaks"] == [], placeholder


def test_a_session_uploaded_before_the_check_is_checked_when_opened(client):
    """The notes capture was already on the volume when this check was added."""
    from app import store

    created = client.post(
        "/api/sessions",
        files={"file": ("old.har", _capture_with_login("still-real-password-1"), "application/json")},
    ).json()
    path = store._dir(created["id"]) / "meta.json"
    old = json.loads(path.read_text())
    del old["credentialLeaks"]
    path.write_text(json.dumps(old))

    opened = client.get(f"/api/sessions/{created['id']}").json()["meta"]
    assert [leak["field"] for leak in opened["credentialLeaks"]] == ["password"]
    assert "credentialLeaks" in json.loads(path.read_text()), "the answer is kept"
