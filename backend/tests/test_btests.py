"""Tests for the tests metiers harness itself (`backend/btests/`).

The harness is the thing that will be trusted to say whether a release works, so
it needs the same scrutiny as the code it checks. Two parts matter most:

* **redaction**, because its output is meant to be pasted into a chat, and
* **the replay stage**, because that is where credentials, a live server and a
  generated script meet, and the only part that cannot be re-run safely by hand.

The replay stage is exercised against a local mock site, so it is covered with
no network, no real credentials and no dependence on any remote service staying
up.
"""
import dataclasses
import json
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from btests import runner, stages
from btests.case import CaptureCase, CaptureExpectation, ReplayExpectation, Target, TreeExpectation
from btests.redact import Redactor
from btests.report import Report
from btests.shape import absent, contains, contains_all, count_at_least, extract

BASH = shutil.which("bash")
CURL = shutil.which("curl")

FRESH_CSRF = "csrf-fresh-9f3a1b7c4d2e8f06"
FRESH_TICKET = "ST-fresh-7c4d2e8f0611a9b3"
STALE_CSRF = "csrf-stale-a7f3c91e4b28d650"
STALE_TICKET = "ST-stale-6b2e8d71f0a94c35"
CAPTURED_USER = "alice"
CAPTURED_PASSWORD = "hunter2ZZ"
SUPPLIED_USER = "the-real-account"
SUPPLIED_PASSWORD = "the-real-password"

#: A page shaped like a weekly schedule, so the marker DSL has something real to
#: check. Same structure as the agenda case looks for, minus the French.
PAGE = (
    "<html><head><title>Timetable</title></head><body>"
    '<form name="formul" action="Week.asp" method="post">'
    "<table>"
    "<tr><td>Monday</td><td>Tuesday</td><td>Wednesday</td>"
    "<td>Thursday</td><td>Friday</td></tr>"
    "<tr><td onmouseover=\"Event('1')\">Maths</td>"
    "<td onmouseover=\"Event('2')\">Physics</td></tr>"
    "</table><span>Total: 4H30mn</span></form></body></html>"
)
LOGIN_PAGE = '<html><form action="/session"><input name="password" type="password"></form></html>'

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")


# ------------------------------------------------------------------ redaction


def test_registered_literals_never_survive():
    redact = Redactor()
    redact.literal(CAPTURED_PASSWORD, "pw")
    out = redact.text(f"password={CAPTURED_PASSWORD}&next=1")
    assert CAPTURED_PASSWORD not in out
    assert redact.audit(out) == []


def test_audit_reports_a_leak_rather_than_hiding_it():
    redact = Redactor()
    redact.literal(CAPTURED_PASSWORD, "pw")
    # A path that bypassed text(), which is exactly what the audit exists for.
    assert redact.audit(f"oops {CAPTURED_PASSWORD}") == ["pw of 9 chars"]


def test_the_same_secret_reads_the_same_way_twice_in_one_run():
    """So a reader can tell that step 2 sent what step 1 extracted."""
    redact = Redactor()
    once = redact.text(f"ticket={FRESH_TICKET}")
    twice = redact.text(f"ticket={FRESH_TICKET}")
    assert once == twice and FRESH_TICKET not in once


def test_two_runs_cannot_be_correlated():
    """The salt is per-run, so a transcript cannot confirm a guessed secret."""
    first = Redactor().text(f"ticket={FRESH_TICKET}")
    second = Redactor().text(f"ticket={FRESH_TICKET}")
    assert first != second


def test_what_a_reader_needs_is_left_alone():
    """Over-redaction makes a transcript useless, which is its own failure."""
    redact = Redactor()
    readable = [
        "https://cas.example.org/cas/login?service=https%3A%2F%2Fapp.example.org",
        "step 07: HTTP 302 POST /idp/profile/SAML2/Redirect/SSO",
        "note: sessionIdentification_118 is absent from the response",
        "build 4cce4289f667 | sourceSha 02cc5c0999e5e16b | python 3.12.8",
        'class="GEDcellsouscategorie"  shib_idp_session  ASPSESSIONIDQATCRCAS',
        "Lundi Mardi Mercredi Jeudi Vendredi Samedi Dimanche",
    ]
    for line in readable:
        assert redact.text(line) == line, line


def test_secrets_are_redacted_wherever_they_appear():
    redact = Redactor()
    for line, secret in [
        (f"SAMLResponse={'PHNhbWwycDpSZXNwb25zZQ' * 3}", "PHNhbWwycDpSZXNwb25zZQ"),
        ("Set-Cookie: sid=9f3a1b7c4d2e8f06a1b7; Path=/", "9f3a1b7c4d2e8f06a1b7"),
        (f"  TICKET={FRESH_TICKET}", FRESH_TICKET),
        ("token=aec51fa8-ab7f-4c69-8f22-fe5349b2e4", "aec51fa8-ab7f-4c69-8f22"),
    ]:
        assert secret not in redact.text(line), line


def test_a_kept_value_is_exempt_but_cannot_shelter_a_secret():
    redact = Redactor()
    redact.literal("s3cret-value-here", "pw")
    redact.keep("Linux-7.0.0-38-generic-x86_64-with-glibc2.43")
    out = redact.text("Linux-7.0.0-38-generic-x86_64-with-glibc2.43 and s3cret-value-here")
    assert "Linux-7.0.0-38-generic-x86_64-with-glibc2.43" in out
    assert "s3cret-value-here" not in out


# ------------------------------------------------------------ target and shape


def test_the_target_is_resolved_by_path_not_by_substring():
    """The trap the real capture sets.

    `/Eplug/Agenda/Agenda.asp` appears inside the *query* of a redirector two
    requests earlier, so a substring match picks the wrong request -- a
    different URL with a different chain.
    """
    entries = [
        {"id": 303, "path": "/commun/aspxtoasp.aspx", "method": "GET", "status": 200,
         "url": "https://x/commun/aspxtoasp.aspx?url=/Eplug/Agenda/Agenda.asp&t=1"},
        {"id": 305, "path": "/Eplug/Agenda/Agenda.asp", "method": "GET", "status": 200,
         "url": "https://x/Eplug/Agenda/Agenda.asp?token=1"},
    ]
    found = stages.resolve_target(entries, Target(path="/Eplug/Agenda/Agenda.asp"))
    assert found == 305


def test_an_unresolvable_target_says_where_the_path_did_turn_up():
    entries = [
        {"id": 1, "path": "/go", "method": "GET", "status": 200,
         "url": "https://x/go?url=/the/page"},
    ]
    with pytest.raises(LookupError) as error:
        stages.resolve_target(entries, Target(path="/the/page"))
    assert "/go" in str(error.value)


def test_shape_checks_say_what_was_missing():
    outcome = contains_all(WEEKDAYS, label="weekdays").run(PAGE.replace("Friday", "X"))
    assert not outcome.ok
    assert "4/5" in outcome.detail and "Friday" in outcome.detail


def test_anti_markers_catch_a_login_page_answering_200():
    assert absent('name="password"', why="bounced to login").run(PAGE).ok
    assert not absent('name="password"', why="bounced to login").run(LOGIN_PAGE).ok


def test_an_extract_reports_a_value_and_never_fails():
    outcome = extract(r"Total:\s*([^<]+)", label="hours").run("nothing here")
    assert outcome.ok and outcome.advisory


# ------------------------------------------------------------------ discovery


def test_the_shipped_cases_all_load():
    rows = runner.catalogue()
    assert {identity for identity, _, _ in rows} >= {"server", "agenda"}
    assert runner.discover(only=["agenda"]), "the reference case produces stages"


def test_only_selects_one_case():
    titles = [stage.title for stage in runner.discover(only=["agenda"])]
    assert titles and all("agenda" in title for title in titles)


# ------------------------------------- the replay log, as the harness reads it


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_the_stage_recognises_both_of_grabs_verdicts(tmp_path):
    """The harness parses `grab`'s own words, so the two must stay in step.

    `grab` reports two different things -- the value is not in the response
    anywhere a pattern could read it, or it is there and named and still
    unreadable -- and the harness treats them completely differently: the first
    is the live site differing from the capture, the second is a gap in this
    project's extractor. Getting them the wrong way round, or matching neither
    after a reworded message, would quietly send every diagnosis to the wrong
    place. So this runs the real helper and matches the real regexes.
    """
    import re as regex
    import subprocess

    from app import replay

    helper = regex.search(r"^grab\(\) \{.*?^\}", replay._GRAB, regex.M | regex.S)
    assert helper, "grab() must be findable in the generated script"

    (tmp_path / "gone.headers").write_text("")
    (tmp_path / "gone.body").write_text("<p>Authentication failed</p>")
    (tmp_path / "named.headers").write_text("")
    # named, with something value-shaped after it, and no way to bound it
    (tmp_path / "named.body").write_text('{"csrf_token": "' + "x" * 40)

    harness = tmp_path / "run.sh"
    harness.write_text(
        f"set -uo pipefail\n{helper.group(0)}\n"
        f'grab "{tmp_path}/gone" auth CAPTURED >/dev/null\n'
        f'grab "{tmp_path}/named" csrf_token CAPTURED >/dev/null\n'
    )
    done = subprocess.run([BASH, str(harness)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr

    assert stages._ABSENT.findall(done.stderr) == ["auth"]
    assert stages._UNPARSEABLE.findall(done.stderr) == ["csrf_token"]


def test_the_harness_repeats_the_scripts_verdict_on_a_curl_failure():
    """A complete response is a warning; an incomplete one is a failure.

    The script is the only thing that knows whether a body arrived, so the
    harness reads its verdict rather than forming its own.
    """
    arrived = (
        "step 28: curl exited 56 after HTTP 200 with 69243 bytes -- the response arrived\n"
    )
    incomplete = "step 07: curl exited 7 with no status -- the request did not complete\n"
    assert stages._CURL_FAILED.findall(arrived) == [
        ("28", "curl exited 56 after HTTP 200 with 69243 bytes -- the response arrived")
    ]
    found = stages._CURL_FAILED.findall(incomplete)
    assert found and "the response arrived" not in found[0][1]


# -------------------------------------------------------------- the mock site


class Site(BaseHTTPRequestHandler):
    received: dict = {}
    #: Answer the sign-in with a login page instead, as a signed-out site does.
    signed_out: bool = False

    def log_message(self, *args):
        pass

    def _send(self, status, body=b"", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/login":
            body = (
                f'<html><form method="post" action="/session">'
                f'<input type="hidden" name="csrf" value="{FRESH_CSRF}">'
                f"</form></html>"
            ).encode()
            self._send(200, body, [("Content-Type", "text/html"),
                                   ("Set-Cookie", "sid=server-issued-session; Path=/")])
        elif url.path == "/week":
            Site.received["ticket"] = parse_qs(url.query).get("ticket", [""])[0]
            page = LOGIN_PAGE if Site.signed_out else PAGE
            self._send(200, page.encode(), [("Content-Type", "text/html")])
        else:
            self._send(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode())
        Site.received["username"] = form.get("username", [""])[0]
        Site.received["password"] = form.get("password", [""])[0]
        self._send(302, headers=[("Location", f"/week?ticket={FRESH_TICKET}")])


@pytest.fixture
def site():
    Site.received = {}
    Site.signed_out = False
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


#: In the capture but not in the live login page -- the shape of every
#: "not in the live response" note the real case reports.
RETIRED_FIELD = "stale-extra-4b9f2c71e8"


def capture_of(base: str, *, retired_field: bool = False) -> bytes:
    """A capture of that flow taken earlier, full of stale values.

    ``retired_field`` adds a value the capture carried and the live site has
    since stopped rendering.
    """

    def entry(method, url, status, *, resp=None, set_cookie=None, body="", post=None,
              cookies=None):
        headers = list(resp or [])
        jar = []
        if set_cookie:
            headers.append({"name": "Set-Cookie", "value": f"{set_cookie}; Path=/"})
            name, _, value = set_cookie.partition("=")
            jar = [{"name": name, "value": value}]
        return {
            "startedDateTime": "2026-10-20T10:00:00.000+02:00", "time": 10,
            "request": {
                "method": method, "url": url, "httpVersion": "HTTP/1.1",
                "headers": [{"name": "Content-Type",
                             "value": "application/x-www-form-urlencoded"}] if post else [],
                "cookies": [{"name": n, "value": v} for n, v in (cookies or [])],
                "queryString": [{"name": k, "value": v[0]}
                                for k, v in parse_qs(urlparse(url).query).items()],
                "headersSize": -1, "bodySize": -1,
                **({"postData": post} if post else {}),
            },
            "response": {
                "status": status, "statusText": "", "httpVersion": "HTTP/1.1",
                "headers": headers, "cookies": jar,
                "content": {"size": len(body), "mimeType": "text/html", "text": body},
                "redirectURL": "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 5, "receive": 5},
        }

    retired = (
        f'<input type="hidden" name="extra" value="{RETIRED_FIELD}">'
        if retired_field
        else ""
    )
    sent = [{"name": "csrf", "value": STALE_CSRF},
            {"name": "username", "value": CAPTURED_USER},
            {"name": "password", "value": CAPTURED_PASSWORD}]
    if retired_field:
        sent.append({"name": "extra", "value": RETIRED_FIELD})

    entries = [
        entry("GET", f"{base}/login", 200, set_cookie="sid=captured-session-value",
              body=f'<form method="post" action="{base}/session">'
                   f'<input type="hidden" name="csrf" value="{STALE_CSRF}">'
                   f'{retired}</form>'),
        entry("POST", f"{base}/session", 302, cookies=[("sid", "captured-session-value")],
              post={"mimeType": "application/x-www-form-urlencoded",
                    "text": "&".join(f"{p['name']}={p['value']}" for p in sent),
                    "params": sent},
              resp=[{"name": "Location", "value": f"{base}/week?ticket={STALE_TICKET}"}]),
        entry("GET", f"{base}/week?ticket={STALE_TICKET}", 200,
              cookies=[("sid", "captured-session-value")], body=PAGE),
    ]
    return json.dumps({"log": {"version": "1.2", "creator": {"name": "Firefox"},
                               "pages": [], "entries": entries}}).encode()


class Adapter:
    """The Client interface, served by fastapi's in-process test client.

    The stages only ever touch these methods, so this covers the whole stage
    pipeline without standing up a real socket for the app under test. `Client`
    itself is exercised by the suite in test_api.py, which drives the same
    routes.
    """

    def __init__(self, inner):
        self.inner = inner

    class _Answer:
        def __init__(self, response, seconds=0.0):
            self.status = response.status_code
            self.body = response.content
            self.seconds = seconds

        @property
        def text(self):
            return self.body.decode("utf-8", "replace")

        def json(self):
            return json.loads(self.body)

    def _get(self, path, expect=200):
        answer = self._Answer(self.inner.get(path))
        assert answer.status == expect, f"{path} -> {answer.status}: {answer.text[:200]}"
        return answer

    def upload(self, path, timeout=None):
        with open(path, "rb") as handle:
            response = self.inner.post(
                "/api/sessions", files={"file": (Path(path).name, handle.read(), "application/json")}
            )
        answer = self._Answer(response)
        assert answer.status == 201, answer.text[:300]
        return answer

    def session(self, sid):
        return self._get(f"/api/sessions/{sid}")

    def graph(self, sid, target):
        return self._get(f"/api/sessions/{sid}/graph?target={target}")

    def script(self, sid, target):
        return self._get(f"/api/sessions/{sid}/path.sh?target={target}")

    def health(self):
        return self._get("/api/health")

    def diagnostics(self, target=None):
        return self._get("/api/diagnostics")

    def get(self, path, **kwargs):
        return self._get(path)

    def drop(self, sid):
        return self._Answer(self.inner.delete(f"/api/sessions/{sid}"))


def case_for(capture_name: str, *, status=200) -> CaptureCase:
    return CaptureCase(
        id="mock",
        title="a synthetic sign-in through to a weekly timetable",
        capture=capture_name,
        target=Target(path="/week", pick="last", method="GET"),
        capture_expect=CaptureExpectation(min_entries=3, creator="Firefox"),
        tree=TreeExpectation(
            root_label="credentials submitted",
            starts_at_login=True,
            spine_length_at_least=2,
            required_at_least=3,
            ancestors_at_least=3,
            edges=(("token", "ticket"),),
        ),
        replay=ReplayExpectation(
            status=status,
            shape=(
                contains_all(WEEKDAYS, label="weekday columns"),
                contains('action="Week.asp"', label="the timetable form"),
                count_at_least("Event(", 1, label="scheduled events"),
                extract(r"Total:\s*([^<]+)", label="hours counted"),
            ),
            anti_shape=(
                absent('name="password"', why="bounced back to the sign-in",
                       label="not the login page"),
            ),
        ),
    )


@pytest.fixture
def context(tmp_path, monkeypatch):
    """A Context wired to a throwaway server and a throwaway capture directory."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    import app.config
    import app.main
    import app.store

    monkeypatch.setattr(app.config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(app.store, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)

    redact = Redactor()
    report = Report(redact, stream=open(os.devnull, "w"), colour=False)
    from conftest import sign_in

    inner = TestClient(app.main.app)
    sign_in(inner)
    made = runner.Context(
        Adapter(inner),
        report,
        redact,
        {
            "capture_dir": str(tmp_path / "captures"),
            "timeout": 90.0,
            "allow_prompt": False,
        },
    )
    (tmp_path / "captures").mkdir()
    return made


def write_capture(context, site, name="mock.har", **kwargs) -> CaptureCase:
    (context.capture_dir / name).write_bytes(capture_of(site, **kwargs))
    return case_for(name)


# --------------------------------------------------------------- the pipeline


def test_analyse_and_generate_pass_on_a_well_formed_capture(context, site):
    case = write_capture(context, site)
    stages.analyse(context, case)
    stages.generate(context, case)
    assert context.failures == [], context.failures
    assert context.state["credential_vars"] == ["RT_PASSWORD", "RT_USERNAME"]
    # The capture's own password must not survive into a shareable script.
    assert CAPTURED_PASSWORD not in context.state["script"]


def test_analyse_fails_loudly_when_the_tree_comes_out_the_wrong_shape(context, site):
    """The 10-vs-28 bug, in miniature: one number moves and nothing else does."""
    case = write_capture(context, site)
    wrong = dataclasses.replace(case, tree=TreeExpectation(ancestors_at_least=99))
    stages.analyse(context, wrong)
    labels = [label for label, _, _ in context.failures]
    assert labels == ["ancestors is at least 99"]
    assert "the chain collapsed" in context.failures[0][1]
    assert all(blame == "code" for _, _, blame in context.failures)


def test_a_missing_capture_skips_with_instructions(context):
    """A clean clone has no captures, and must still be able to run the suite."""
    case = case_for("not-here.har")
    with pytest.raises(runner.Skip) as skipped:
        stages.analyse(context, case)
    assert "not-here.har" in str(skipped.value)
    assert "captures/README.md" in str(skipped.value)
    assert context.failures == []


@pytest.mark.skipif(not (BASH and CURL), reason="needs bash and curl to run a replay")
def test_the_replay_stage_reaches_the_page_and_cleans_up(context, site, monkeypatch):
    case = write_capture(context, site)
    monkeypatch.setenv("RT_USERNAME", SUPPLIED_USER)
    monkeypatch.setenv("RT_PASSWORD", SUPPLIED_PASSWORD)

    stages.analyse(context, case)
    stages.generate(context, case)
    before = set(Path(os.environ.get("TMPDIR", "/tmp")).glob("request-tree-*"))
    stages.replay(context, case)

    assert context.failures == [], context.failures
    # The credentials that reached the site are the ones supplied now, not the
    # ones in the capture.
    assert Site.received["username"] == SUPPLIED_USER
    assert Site.received["password"] == SUPPLIED_PASSWORD
    # And the ticket was re-extracted from the live redirect.
    assert Site.received["ticket"] == FRESH_TICKET
    # Nothing left in /tmp, and nothing secret in the transcript.
    assert set(Path(os.environ.get("TMPDIR", "/tmp")).glob("request-tree-*")) == before
    assert context.redact.audit(context.report.full_text()) == []
    assert SUPPLIED_PASSWORD not in context.report.full_text()


@pytest.mark.skipif(not (BASH and CURL), reason="needs bash and curl to run a replay")
def test_a_signed_out_site_is_blamed_upstream_not_on_the_code(context, site, monkeypatch):
    """A 200 carrying a login page is the failure this suite exists to catch."""
    case = write_capture(context, site)
    monkeypatch.setenv("RT_USERNAME", SUPPLIED_USER)
    monkeypatch.setenv("RT_PASSWORD", SUPPLIED_PASSWORD)
    stages.analyse(context, case)
    stages.generate(context, case)
    Site.signed_out = True

    stages.replay(context, case)

    assert context.failures, "a login page must not pass as a result"
    assert {blame for _, _, blame in context.failures} == {"upstream"}
    labels = " ".join(label for label, _, _ in context.failures)
    assert "login page" in labels or "weekday" in labels


@pytest.mark.skipif(not (BASH and CURL), reason="needs bash and curl to run a replay")
def test_a_value_the_live_site_no_longer_renders_is_explained_or_flagged(
    context, site, monkeypatch
):
    """These notes are routine, and that is exactly why they need labelling.

    A field the capture carried and the live site has dropped is normal -- the
    captured value is replayed and the flow carries on. But four identical
    "normal when..." lines tell a reader nothing about which is which, and hide
    the one that is new. So a case explains the ones it knows about, and
    anything else is called out as unexplained.
    """
    import dataclasses as dc

    case = write_capture(context, site, retired_field=True)
    monkeypatch.setenv("RT_USERNAME", SUPPLIED_USER)
    monkeypatch.setenv("RT_PASSWORD", SUPPLIED_PASSWORD)

    stages.analyse(context, case)
    stages.generate(context, case)
    stages.replay(context, case)

    transcript = context.report.full_text()
    assert context.failures == [], "a dropped field must not fail the run"
    assert "extra is not in the live response" in transcript
    assert "new to this case" in transcript, "an unexplained note must be flagged"

    # Now the case knows about it, and says so instead.
    context.report.transcript.clear()
    context.failures = []
    known = dc.replace(
        case,
        replay=dc.replace(
            case.replay,
            known_notes=(("extra", "the sign-in page stopped rendering it"),),
        ),
    )
    stages.replay(context, known)
    retold = context.report.full_text()
    assert "the sign-in page stopped rendering it" in retold
    assert "new to this case" not in retold


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_replay_skips_rather_than_fails_without_credentials(context, site, monkeypatch):
    case = write_capture(context, site)
    monkeypatch.delenv("RT_USERNAME", raising=False)
    monkeypatch.delenv("RT_PASSWORD", raising=False)
    stages.analyse(context, case)
    stages.generate(context, case)
    with pytest.raises(runner.Skip) as skipped:
        stages.replay(context, case)
    assert "RT_PASSWORD" in str(skipped.value)
    assert context.failures == []


def test_a_script_carrying_a_value_it_should_be_given_is_a_failure(context, site):
    """The property, asserted rather than assumed.

    `${RT_X:-captured}` runs without being given anything, which means the file
    carries the value -- a password, or an identifier that opens a record on its
    own. The check exists so that reintroducing a default is caught here rather
    than noticed by whoever the script gets shared with.
    """
    case = write_capture(context, site)
    stages.analyse(context, case)
    stages.generate(context, case)
    assert context.failures == [], context.failures
    script = context.state["script"]
    assert "need RT_PASSWORD " in script, "the generator stopped requiring it"
    assert stages._OPTIONAL_VAR.findall(script) == [], "a real script has no defaults"

    # And the check fires on the shape it is there to catch.
    assert stages._OPTIONAL_VAR.findall('--data "${RT_PASSWORD:-hunter2ZZ}"') == [
        "RT_PASSWORD"
    ]
    assert stages._OPTIONAL_VAR.findall('--data "${RT_PASSWORD:?set it}"') == []


def test_a_case_can_generate_its_own_non_credential_input():
    """So a case whose only requirement is a unique id stays unattended.

    The alternative -- a captured identifier reused every run -- is exactly what
    the generated script refuses to carry, and for the same reason: it would
    still open that record tomorrow.
    """
    first = stages._generate("random-hex")
    second = stages._generate("random-hex")
    assert len(first) == 64 and int(first, 16) >= 0
    assert first != second, "a reused identifier is the thing being avoided"
    assert len(stages._generate("random-uuid").split("-")) == 5
    with pytest.raises(ValueError, match="random-hex"):
        stages._generate("whatever-i-felt-like")


@pytest.mark.skipif(not (BASH and CURL), reason="needs bash and curl to run a replay")
def test_a_generated_input_is_used_and_redacted(context, site, monkeypatch):
    """The value reaches the script, and never the transcript."""
    import dataclasses as dc

    case = write_capture(context, site, retired_field=True)
    monkeypatch.setenv("RT_USERNAME", SUPPLIED_USER)
    monkeypatch.setenv("RT_PASSWORD", SUPPLIED_PASSWORD)
    monkeypatch.delenv("RT_CSRF", raising=False)

    stages.analyse(context, case)
    stages.generate(context, case)
    # This capture has no minted value of its own, so declare one that is not
    # required and confirm the harness does not invent work for itself.
    with_inputs = dc.replace(
        case, replay=dc.replace(case.replay, inputs=(("RT_NOT_NEEDED", "random-hex"),))
    )
    stages.replay(context, with_inputs)
    assert context.failures == []
    assert "RT_NOT_NEEDED" not in context.report.full_text()


def test_a_replay_that_made_no_request_is_not_blamed_on_the_live_site():
    """The two ways a script can produce nothing, told apart.

    This is not bookkeeping. A real run reported "0 of 34 steps reported a
    status" and blamed the university's servers, when in fact the script had
    aborted on its own first line. Blaming upstream for that sends the reader to
    look at a site that is working perfectly.
    """
    missing_input = "\nmissing: RT_EMAIL\n      the account name you sign in to x with.\n"
    own_fault = "/tmp/x/chain.sh: line 173: REFURL: unbound variable\n"

    assert stages._MISSING_INPUT.findall(missing_input) == ["RT_EMAIL"]
    assert stages._MISSING_INPUT.findall(own_fault) == []
    # And neither is mistaken for a step having run.
    assert stages._STEP.findall(missing_input + own_fault) == []


def test_a_saved_body_is_decoded_in_the_charset_its_server_declared(tmp_path):
    """The grades page is ISO-8859-1: read as UTF-8, "pédagogique" never matches."""
    from btests.stages import _read_body

    (tmp_path / "step38.headers").write_text(
        "HTTP/1.1 302 \r\nLocation: /x\r\n\r\n"
        "HTTP/1.1 200 \r\nContent-Type: text/html;charset=ISO-8859-1\r\n\r\n"
    )
    (tmp_path / "step38.body").write_bytes("<title>Mon dossier pédagogique</title>".encode("latin-1"))
    assert "pédagogique" in _read_body(tmp_path / "step38")

    (tmp_path / "step39.body").write_bytes("présences".encode())   # no headers: UTF-8
    assert _read_body(tmp_path / "step39") == "présences"


def test_moodle_session_key_never_reaches_the_transcript():
    """Ten characters: under the length floor that keeps short words readable."""
    from btests.redact import Redactor

    redact = Redactor()
    for line in ("  SESSKEY=Z1aWBDjavD", "service.php?sesskey=WQ4IGGANvC&info=x",
                 '"sesskey":"WQ4IGGANvC"'):
        out = redact(line)
        assert "Z1aWBDjavD" not in out and "WQ4IGGANvC" not in out, out


@pytest.mark.skipif(not (BASH and CURL), reason="needs bash and curl to run a replay")
def test_the_same_account_is_asked_for_once_a_run(context, site, monkeypatch):
    """Four cases signing in at the same CAS should not mean typing it four times."""
    import builtins

    from btests import prompt

    asked: list[str] = []
    monkeypatch.setattr(prompt, "interactive", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda q: asked.append(q) or SUPPLIED_USER)
    monkeypatch.setattr(prompt.getpass, "getpass", lambda q: asked.append(q) or SUPPLIED_PASSWORD)
    monkeypatch.delenv("RT_USERNAME", raising=False)
    monkeypatch.delenv("RT_PASSWORD", raising=False)
    context.allow_prompt = True

    for name in ("first.har", "second.har"):
        case = write_capture(context, site, name=name)
        stages.analyse(context, case)
        stages.generate(context, case)
        stages.replay(context, case)
        assert context.failures == [], context.failures

    assert len(asked) == 2, asked                     # username and password, once
    assert Site.received["password"] == SUPPLIED_PASSWORD
    assert "reused from earlier in this run" in context.report.full_text()
    assert SUPPLIED_PASSWORD not in context.report.full_text()

    # Somewhere else entirely: the password typed for this site is not offered.
    host = next(iter(context.answers["RT_PASSWORD"][1]))
    context.answers = {v: (value, frozenset({"elsewhere.test"}))
                       for v, (value, _) in context.answers.items()}
    case = write_capture(context, site, name="third.har")
    stages.analyse(context, case)
    stages.generate(context, case)
    stages.replay(context, case)
    assert len(asked) == 4, (host, asked)
