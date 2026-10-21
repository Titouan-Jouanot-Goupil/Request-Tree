"""End-to-end: generate a script from a capture, run it against a live server.

The capture is full of stale values. The server only accepts fresh ones and
records what it was actually sent, so if the script re-extracts correctly the
server sees the fresh values -- and if it replays the capture blindly, it does
not. That is the whole feature, tested the only way that really proves it.
"""
import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from app import har, replay
from app.graph import DependencyGraph

BASH = shutil.which("bash")
CURL = shutil.which("curl")
pytestmark = pytest.mark.skipif(
    not (BASH and CURL), reason="needs bash and curl to run a replay"
)

# Realistic shapes: the engine only traces values distinctive enough that
# finding them in a response means something, so a run of zeroes would be
# filtered out as too low-entropy to attribute.
FRESH_CSRF = "csrf-fresh-9f3a1b7c4d2e8f06"
FRESH_TICKET = "ST-fresh-7c4d2e8f0611a9b3"
STALE_CSRF = "csrf-stale-a7f3c91e4b28d650"
STALE_TICKET = "ST-stale-6b2e8d71f0a94c35"

#: What the capture recorded. A browser would have scrubbed these on export; the
#: point is that neither reaches the server during a replay.
CAPTURED_USER = "alice"
CAPTURED_PASSWORD = "hunter2ZZ"
#: What the operator supplies at run time.
SUPPLIED_USER = "the-real-account"
SUPPLIED_PASSWORD = "the-real-password"


class Recorder(BaseHTTPRequestHandler):
    received: dict = {}
    #: Flipped by the divergence test to simulate a replay that cannot sign in.
    reject: bool = False

    def log_message(self, *args):
        pass  # keep pytest output clean

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/login":
            body = (
                '<html><form method="post" action="/session">'
                f'<input type="hidden" name="csrf" value="{FRESH_CSRF}">'
                "</form></html>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Set-Cookie", "sid=server-issued-session; Path=/")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/app":
            Recorder.received["ticket"] = parse_qs(url.query).get("ticket", [""])[0]
            Recorder.received["app_cookie"] = self.headers.get("Cookie", "")
            body = b"<html>the page you wanted</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode())
        if Recorder.reject:
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        Recorder.received["csrf"] = form.get("csrf", [""])[0]
        Recorder.received["username"] = form.get("username", [""])[0]
        Recorder.received["password"] = form.get("password", [""])[0]
        Recorder.received["session_cookie"] = self.headers.get("Cookie", "")
        self.send_response(302)
        self.send_header("Location", f"/app?ticket={FRESH_TICKET}")
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.fixture
def server():
    Recorder.received = {}
    Recorder.reject = False
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def capture_of(base: str) -> bytes:
    """A HAR of the same flow, recorded earlier, carrying stale values."""

    def entry(method, url, status, *, req=None, resp=None, cookies=None,
              set_cookie=None, body="", post=None):
        headers = list(resp or [])
        cookie_list = []
        if set_cookie:
            headers.append({"name": "Set-Cookie", "value": f"{set_cookie}; Path=/"})
            name, _, value = set_cookie.partition("=")
            cookie_list = [{"name": name, "value": value}]
        query = [
            {"name": k, "value": v[0]}
            for k, v in parse_qs(urlparse(url).query).items()
        ]
        return {
            "startedDateTime": "2026-10-20T10:00:00.000+02:00",
            "time": 10,
            "request": {
                "method": method, "url": url, "httpVersion": "HTTP/1.1",
                "headers": list(req or []),
                "cookies": [{"name": n, "value": v} for n, v in (cookies or [])],
                "queryString": query, "headersSize": -1, "bodySize": -1,
                **({"postData": post} if post else {}),
            },
            "response": {
                "status": status, "statusText": "", "httpVersion": "HTTP/1.1",
                "headers": headers, "cookies": cookie_list,
                "content": {"size": len(body), "mimeType": "text/html", "text": body},
                "redirectURL": "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 5, "receive": 5},
        }

    entries = [
        entry("GET", f"{base}/login", 200,
              set_cookie="sid=captured-session-value",
              body=f'<form method="post" action="{base}/session">'
                   f'<input type="hidden" name="csrf" value="{STALE_CSRF}"></form>'),
        entry("POST", f"{base}/session", 302,
              cookies=[("sid", "captured-session-value")],
              req=[{"name": "Content-Type", "value": "application/x-www-form-urlencoded"}],
              post={
                  "mimeType": "application/x-www-form-urlencoded",
                  "text": f"csrf={STALE_CSRF}&username={CAPTURED_USER}&password={CAPTURED_PASSWORD}",
                  "params": [
                      {"name": "csrf", "value": STALE_CSRF},
                      {"name": "username", "value": CAPTURED_USER},
                      {"name": "password", "value": CAPTURED_PASSWORD},
                  ],
              },
              resp=[{"name": "Location", "value": f"{base}/app?ticket={STALE_TICKET}"}]),
        entry("GET", f"{base}/app?ticket={STALE_TICKET}", 200,
              cookies=[("sid", "captured-session-value")],
              body="<html>the page you wanted</html>"),
    ]
    return json.dumps({"log": {"version": "1.2", "creator": {"name": "synthetic"},
                               "pages": [], "entries": entries}}).encode()


def run_chain(server, tmp_path):
    raw = capture_of(server)
    entries, _ = har.parse(raw)
    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    spine, _ = graph.spine(len(entries) - 1)
    # Mirror what the endpoint does: run the chain plus its dependencies.
    steps = sorted(graph.required_set(spine))
    script = replay.as_curl_script(graph, steps, len(entries) - 1, chain=spine)
    path = tmp_path / "chain.sh"
    path.write_text(script)
    # The script refuses to bake credentials in, so the caller supplies them.
    environment = {
        **os.environ,
        "RT_USERNAME": SUPPLIED_USER,
        "RT_PASSWORD": SUPPLIED_PASSWORD,
    }
    result = subprocess.run(
        [BASH, str(path)], capture_output=True, text=True, timeout=60, env=environment
    )
    return script, result, steps


def test_replay_sends_the_servers_fresh_values_not_the_captured_ones(server, tmp_path):
    script, result, steps = run_chain(server, tmp_path)
    # the login page is not a step of the chain, but it mints the CSRF token the
    # first step spends, so the script has to perform it
    assert len(steps) == 3, script

    # the script ran cleanly
    assert result.returncode == 0, result.stderr

    # and the server was handed what it had just issued, not what was captured
    assert Recorder.received["csrf"] == FRESH_CSRF, result.stdout + result.stderr
    assert Recorder.received["ticket"] == FRESH_TICKET, result.stdout + result.stderr
    assert STALE_CSRF not in str(Recorder.received.values())
    assert STALE_TICKET not in str(Recorder.received.values())

    # the cookie the server set during the replay was carried forward
    assert "server-issued-session" in Recorder.received["app_cookie"]
    assert "captured-session-value" not in Recorder.received["app_cookie"]


def test_every_step_reports_a_matching_status(server, tmp_path):
    _, result, steps = run_chain(server, tmp_path)
    for step in range(1, len(steps) + 1):
        assert f"step {step:02d}: HTTP" in result.stdout, result.stdout
    assert "the capture had" not in result.stderr
    assert "diverged" not in result.stderr


def test_no_extraction_falls_back(server, tmp_path):
    _, result, _ = run_chain(server, tmp_path)
    assert "could not re-extract" not in result.stderr, result.stderr


def test_a_successful_run_leaves_no_credentials_behind(server, tmp_path):
    """The cleanup tests use a chain that cannot connect. This one actually
    completes, with real cookies written to the jar, and must still clean up."""
    import glob
    import re

    _, result, _ = run_chain(server, tmp_path)
    assert result.returncode == 0

    match = re.search(r"responses: (\S+)", result.stdout)
    assert match, result.stdout
    workspace = match.group(1)
    assert "request-tree-" in workspace
    assert not glob.glob(workspace), f"{workspace} survived the run"


def test_a_server_that_rejects_the_session_is_reported_as_divergence(server, tmp_path):
    """What actually happened here: the replay cannot sign in, so the server
    answers differently and the script has to say where it went wrong rather
    than only complaining about extractions several steps later."""
    Recorder.reject = True
    _, result, _ = run_chain(server, tmp_path)

    assert "the capture had 302" in result.stderr, result.stderr
    assert "diverged" in result.stderr
    assert "the session was never established" in result.stderr
    # and it still says which step broke first
    assert "step 02: HTTP 403" in result.stderr, result.stderr


def test_the_script_runs_dependencies_that_are_not_chain_steps(server, tmp_path):
    script, _, steps = run_chain(server, tmp_path)
    assert "(dependency, not a step of the chain)" in script
    assert "the other 1 are requests it" in script
    assert len(steps) == 3


def test_a_chain_without_a_login_warns_loudly(load):
    """The user's case: a capture taken when already signed in."""
    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    full, _ = graph.spine(target)
    assert any(s.index in set(full) and s.is_auth for s in graph.seeds)
    assert "contains no login" not in replay.as_curl_script(graph, full, target)

    # the same target, reached by a chain that skips the credential POST
    without = [node for node in full if node not in {
        s.index for s in graph.seeds if s.is_auth
    }]
    script = replay.as_curl_script(graph, without, target)
    assert "WARNING: this chain contains no login" in script
    assert "clear cookies" in script
    assert "contains no login; see the note" in script


def test_the_supplied_credentials_reach_the_server_not_the_captured_ones(server, tmp_path):
    """The whole point of keeping them out of the file: the replay signs in as
    whoever runs it, using a password that was never written to disk."""
    script, result, _ = run_chain(server, tmp_path)
    assert result.returncode == 0, result.stderr

    assert Recorder.received["username"] == SUPPLIED_USER
    assert Recorder.received["password"] == SUPPLIED_PASSWORD
    assert Recorder.received["username"] != CAPTURED_USER
    assert Recorder.received["password"] != CAPTURED_PASSWORD

    # and neither the captured nor the supplied secret is in the file itself
    assert CAPTURED_PASSWORD not in script
    assert SUPPLIED_PASSWORD not in script
