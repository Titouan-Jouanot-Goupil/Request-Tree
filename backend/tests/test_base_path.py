"""Serving under a reverse-proxy sub-path.

nginx forwards the original path untouched when `proxy_pass` has no trailing
URI, so the app has to answer under the prefix itself:

    location /reverse { proxy_pass http://127.0.0.1:8081; }

The bundle is built with relative asset URLs and told where it lives by a <base>
tag injected into the shell, so one image serves any sub-path without a rebuild.
"""
import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import sign_in

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def served(tmp_path, monkeypatch):
    """Reload the app with a given BASE_PATH, since mounting happens at import."""

    def _serve(base: str):
        static = tmp_path / "static"
        (static / "assets").mkdir(parents=True, exist_ok=True)
        (static / "assets" / "index-abc123.js").write_text("console.log(1)")
        (static / "index.html").write_text(
            '<!doctype html><html><head><title>t</title>'
            '<script type="module" src="./assets/index-abc123.js"></script>'
            "</head><body></body></html>"
        )
        (static / "favicon.svg").write_text("<svg/>")

        monkeypatch.setenv("BASE_PATH", base)
        monkeypatch.setenv("STATIC_DIR", str(static))
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
        # store binds DATA_DIR at import, so it has to be reloaded too.
        from app import config, main, store

        importlib.reload(config)
        importlib.reload(store)
        importlib.reload(main)
        store._cache.clear()
        client = TestClient(main.app)
        sign_in(client, config.BASE_PATH)
        return client

    yield _serve
    # leave the modules as the rest of the suite expects them
    monkeypatch.undo()
    from app import config, main, store

    importlib.reload(config)
    importlib.reload(store)
    importlib.reload(main)
    store._cache.clear()


def test_every_route_answers_under_the_prefix(served):
    client = served("/reverse")
    assert client.get("/reverse/api/health").status_code == 200
    assert client.get("/reverse/api/search/fields").status_code == 200
    assert client.get("/reverse/api/sessions").json() == []
    assert client.get("/reverse/").status_code == 200
    assert client.get("/reverse/favicon.svg").status_code == 200
    assert client.get("/reverse/assets/index-abc123.js").status_code == 200


def test_nothing_answers_at_the_root_when_a_prefix_is_set(served):
    """Otherwise a misconfigured proxy would appear to work and then break."""
    client = served("/reverse")
    assert client.get("/api/health").status_code == 404


def test_the_bare_prefix_and_the_root_redirect_into_the_app(served):
    client = served("/reverse")
    for path in ("/reverse", "/"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code in (301, 307, 308), path
        assert response.headers["location"].endswith("/reverse/")


def test_the_shell_is_told_where_it_is_mounted(served):
    client = served("/reverse")
    html = client.get("/reverse/").text
    assert '<base href="/reverse/">' in html
    assert 'window.__BASE_PATH__="/reverse"' in html
    # the asset reference stays relative, so <base> resolves it under the prefix
    assert 'src="./assets/index-abc123.js"' in html


def test_serving_at_the_root_injects_an_empty_base(served):
    client = served("")
    html = client.get("/").text
    assert '<base href="/">' in html
    assert 'window.__BASE_PATH__=""' in html
    assert client.get("/api/health").status_code == 200
    assert client.get("/assets/index-abc123.js").status_code == 200


@pytest.mark.parametrize("configured", ["reverse", "/reverse", "/reverse/", "//reverse//"])
def test_the_prefix_is_accepted_however_it_is_written(served, configured):
    client = served(configured)
    assert client.get("/reverse/api/health").status_code == 200


def test_a_capture_can_be_uploaded_and_analysed_through_the_prefix(served):
    client = served("/reverse")
    data = (FIXTURES / "saml.har").read_bytes()
    created = client.post(
        "/reverse/api/sessions",
        files={"file": ("saml.har", data, "application/json")},
    )
    assert created.status_code == 201
    session = created.json()["id"]

    detail = client.get(f"/reverse/api/sessions/{session}").json()
    target = next(e["id"] for e in detail["entries"] if "Agenda.aspx" in e["url"])
    graph = client.get(
        f"/reverse/api/sessions/{session}/graph", params={"target": target}
    ).json()
    assert graph["rootLabel"] == "credentials submitted"
    assert client.get(
        f"/reverse/api/sessions/{session}/path.sh", params={"target": target}
    ).status_code == 200
