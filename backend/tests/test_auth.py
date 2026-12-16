"""Only admins can use the app, and admins are only made from the command line."""
import pytest
from fastapi.testclient import TestClient

from conftest import TEST_ADMIN, sign_in

#: Every route that reads or changes captures, with a valid-looking id.
GUARDED = [
    ("get", "/api/sessions"),
    ("post", "/api/sessions"),
    ("get", "/api/sessions/" + "0" * 32),
    ("delete", "/api/sessions/" + "0" * 32),
    ("get", "/api/sessions/" + "0" * 32 + "/entries/0"),
    ("get", "/api/sessions/" + "0" * 32 + "/graph?target=0"),
    ("get", "/api/sessions/" + "0" * 32 + "/search?q=x"),
    ("get", "/api/sessions/" + "0" * 32 + "/subtree.har?target=0"),
    ("get", "/api/sessions/" + "0" * 32 + "/path.sh?target=0"),
    ("get", "/api/search/fields"),
    ("get", "/api/diagnostics"),
    ("get", "/api/docs"),
    ("get", "/api/openapi.json"),
    ("get", "/api/auth/me"),
]


@pytest.fixture
def anonymous(tmp_path, monkeypatch):
    from app import config, main, store

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    store._cache.clear()
    with TestClient(main.app) as c:
        yield c


@pytest.mark.parametrize("method,path", GUARDED)
def test_every_route_refuses_anyone_not_signed_in(anonymous, method, path):
    assert getattr(anonymous, method)(path).status_code == 401


def test_health_stays_open_for_the_container_healthcheck(anonymous):
    assert anonymous.get("/api/health").status_code == 200


def test_an_admin_signs_in_and_out(anonymous):
    sign_in(anonymous)
    assert anonymous.get("/api/auth/me").json() == {"username": TEST_ADMIN[0]}
    assert anonymous.get("/api/sessions").status_code == 200
    anonymous.post("/api/auth/logout")
    assert anonymous.get("/api/sessions").status_code == 401


def test_the_cookie_is_http_only(anonymous):
    from app import auth

    auth.set_admin(*TEST_ADMIN)
    response = anonymous.post(
        "/api/auth/login", json={"username": TEST_ADMIN[0], "password": TEST_ADMIN[1]}
    )
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


@pytest.mark.parametrize("username,password", [
    (TEST_ADMIN[0], "wrong-password-1"),
    ("nobody", TEST_ADMIN[1]),
])
def test_a_wrong_username_or_password_is_refused_with_the_same_message(anonymous, username, password):
    from app import auth

    auth.set_admin(*TEST_ADMIN)
    response = anonymous.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 401
    assert response.json()["detail"] == "wrong username or password"
    assert anonymous.get("/api/sessions").status_code == 401


def test_with_no_admin_nobody_can_sign_in(anonymous):
    response = anonymous.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert response.status_code == 401


def test_there_is_no_way_to_sign_up_over_http(anonymous):
    paths = {route.path for route in anonymous.app.routes}
    assert not any("register" in p or "signup" in p or "admins" in p for p in paths)


def test_deleting_an_admin_signs_them_out_everywhere(anonymous):
    from app import auth

    sign_in(anonymous)
    auth.delete_admin(TEST_ADMIN[0])
    assert anonymous.get("/api/sessions").status_code == 401


def test_a_forged_or_expired_cookie_is_refused(anonymous, monkeypatch):
    from app import auth, config

    auth.set_admin(*TEST_ADMIN)
    token = auth.issue(TEST_ADMIN[0])
    payload, signature = token.rsplit(".", 1)
    assert auth.read(token) == TEST_ADMIN[0]
    assert auth.read(payload + "." + "0" * len(signature)) is None
    monkeypatch.setattr(config, "AUTH_SESSION_HOURS", -1)
    assert auth.read(auth.issue(TEST_ADMIN[0])) is None


def test_the_cli_creates_lists_and_deletes_admins(anonymous, monkeypatch, capsys):
    import io

    from app import admin_cli

    monkeypatch.setattr("sys.stdin", io.StringIO("a-long-password\n"))
    assert admin_cli.main(["create", "alice", "--password-stdin"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert admin_cli.main(["create", "bob", "--password-stdin"]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("another-password\n"))
    assert admin_cli.main(["create", "alice", "--password-stdin"]) == 1  # exists already
    assert admin_cli.main(["list"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "alice"

    response = anonymous.post(
        "/api/auth/login", json={"username": "alice", "password": "a-long-password"}
    )
    assert response.status_code == 200
    assert admin_cli.main(["delete", "alice"]) == 0
    assert anonymous.get("/api/sessions").status_code == 401


def test_the_password_file_holds_no_password(anonymous):
    from app import auth, config

    auth.set_admin(*TEST_ADMIN)
    stored = (config.DATA_DIR / "admins.json").read_text()
    assert TEST_ADMIN[1] not in stored and "scrypt$" in stored
