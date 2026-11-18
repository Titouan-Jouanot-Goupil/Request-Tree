"""The curl export has to actually run, with live values rather than stale ones."""
import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from app import har, replay
from app.graph import DependencyGraph, build_view

BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not available")


def script_for(load, name, needle):
    entries, graph, _ = load(name)
    target = next(i for i, e in enumerate(entries) if needle in e.url)
    spine, _ = graph.spine(target)
    return replay.as_curl_script(graph, spine, target), entries, spine, target


@needs_bash
@pytest.mark.parametrize(
    "name,needle",
    [
        ("saml.har", "/portal/Agenda.aspx"),
        ("oauth.har", "/v1/orders"),
        ("form.har", "/api/orders"),
        ("plain.har", "/post/42"),
        ("chrome.har", "/api/session"),
    ],
)
def test_generated_scripts_are_valid_bash(load, name, needle, tmp_path):
    script, *_ = script_for(load, name, needle)
    path = tmp_path / "chain.sh"
    path.write_text(script)
    result = subprocess.run([BASH, "-n", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_token_produced_in_the_chain_becomes_a_variable(load):
    """The whole point: the final request must not hard-code a captured token."""
    script, entries, spine, target = script_for(load, "saml.har", "/portal/Agenda.aspx")

    # The SAML assertion is minted by an earlier step, so it is extracted...
    assert re.search(r'^SAMLRESPONSE="\$\(grab ', script, re.M)
    # ...and spent by the step that posts it, as a variable.
    assert "${SAMLRESPONSE}" in script
    # The stale literal must not be what gets posted.
    stale = next(
        p["value"] for e in entries for p in e.postParams if p["name"] == "SAMLResponse"
    )
    posted = [line for line in script.splitlines() if "--data-urlencode" in line]
    assert not any(stale in line for line in posted)


def test_oauth_bearer_token_is_re_extracted(load):
    script, *_ = script_for(load, "oauth.har", "/v1/orders")
    assert "grab " in script
    assert "${CODE}" in script or "${AUTHORIZATION}" in script
    assert "re-extracted from each live response" in script


def test_values_minted_outside_the_chain_are_flagged_not_faked(load):
    """If no step in the chain produces a value, say so instead of pretending."""
    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    # a chain of one cannot produce anything
    script = replay.as_curl_script(graph, [target], target)
    assert "No value in this chain could be traced" in script
    assert "grab " not in script.split("# --- step")[1]


def test_chain_without_any_traced_value_says_so(load):
    script, *_ = script_for(load, "plain.har", "/post/42")
    assert "No value in this chain could be traced" in script


@needs_bash
def test_grab_extracts_from_the_three_response_shapes(load, tmp_path):
    """Redirect query parameter, HTML form field, JSON property."""
    script, *_ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    helper = re.search(r"^grab\(\) \{.*?^\}", script, re.M | re.S)
    assert helper, "the script must define the grab helper"

    (tmp_path / "a.headers").write_text(
        "HTTP/2 302\r\nlocation: https://idp.test/x?ticket=ST-FRESH-1\r\n\r\n"
    )
    (tmp_path / "a.body").write_text("")
    (tmp_path / "b.headers").write_text("")
    (tmp_path / "b.body").write_text(
        '<form><input type="hidden" name="SAMLResponse" value="PD94FRESH=="></form>'
    )
    (tmp_path / "c.headers").write_text("")
    (tmp_path / "c.body").write_text('{"access_token":"jwt-FRESH","expires_in":3600}')
    (tmp_path / "d.headers").write_text("")
    (tmp_path / "d.body").write_text("nothing useful here")

    harness = tmp_path / "run.sh"
    harness.write_text(
        textwrap.dedent(f"""
        set -euo pipefail
        {helper.group(0)}
        grab "{tmp_path}/a" ticket STALE; echo
        grab "{tmp_path}/b" SAMLResponse STALE; echo
        grab "{tmp_path}/c" access_token STALE; echo
        grab "{tmp_path}/d" nope STALE-FALLBACK; echo
        """)
    )
    result = subprocess.run([BASH, str(harness)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        "ST-FRESH-1",
        "PD94FRESH==",
        "jwt-FRESH",
        "STALE-FALLBACK",
    ]
    assert "nope is not in the response" in result.stderr


def grab_helper(load):
    script, *_ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    helpers = [re.search(rf"^{name}\(\) \{{.*?^\}}", script, re.M | re.S)
               for name in ("grab", "pick", "skipped")]
    assert all(helpers), "the script must define grab, pick and skipped"
    return "MISSING_LIVE=0\n" + "\n".join(helper.group(0) for helper in helpers)


def grab(load, tmp_path, name, fallback, *, body="", headers=""):
    """Run the real `grab` against one saved response. Returns (value, stderr)."""
    (tmp_path / "r.headers").write_text(headers)
    (tmp_path / "r.body").write_text(body)
    harness = tmp_path / "run.sh"
    harness.write_text(
        f"set -uo pipefail\n{grab_helper(load)}\n"
        f'grab "{tmp_path}/r" {name} {fallback}\n'
    )
    done = subprocess.run([BASH, str(harness)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout, done.stderr


@needs_bash
def test_a_curl_failure_reports_how_far_the_step_got(load, tmp_path):
    """Error 56 after a complete response is routine, and saying "may be
    truncated" sends the reader hunting for a problem that is not there.

    OpenSSL 3.x treats a TLS connection closed without close_notify as an
    error, and servers do that after sending a whole response. So the message
    states the facts -- status and size -- instead of a guess.
    """
    script, *_ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    helper = re.search(r"^failed\(\) \{.*?^\}", script, re.M | re.S)
    assert helper, "the script must define the failed helper"

    work = tmp_path / "w"
    work.mkdir()
    (work / "step28.code").write_text("200")
    (work / "step28.body").write_text("x" * 4096)
    (work / "step07.code").write_text("000")
    (work / "step07.body").write_text("")

    harness = tmp_path / "run.sh"
    harness.write_text(
        f'set -uo pipefail\nWORK="{work}"\n{helper.group(0)}\n'
        "failed 28 56\nfailed 07 7\nfailed 09 6\n"
    )
    done = subprocess.run([BASH, str(harness)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr

    arrived, nothing, never_wrote = done.stderr.strip().splitlines()
    assert arrived == (
        "step 28: curl exited 56 after HTTP 200 with 4096 bytes -- the response arrived"
    )
    # A recorded 000, and a step that wrote nothing at all, are both incomplete.
    assert nothing.endswith("the request did not complete")
    assert never_wrote.endswith("the request did not complete")


@needs_bash
def test_grab_reads_an_unquoted_object_key(load, tmp_path):
    """Every JavaScript object literal writes its keys bare."""
    value, _ = grab(
        load, tmp_path, "token", "STALE",
        body='<script>var cfg = {token: "live-7f3a91e4b2", mode: 1};</script>',
    )
    assert value == "live-7f3a91e4b2"


@needs_bash
def test_a_name_with_no_value_after_it_is_reported_as_unavailable(load, tmp_path):
    """The shape this capture actually contains.

    A page that builds its own next URL writes the parameter name followed by a
    quote and a variable:

        self.location.href = ... + '?auth=' + providerName;

    The value does not exist until the browser runs that line, so there is
    nothing for any pattern to read. Saying "none of the patterns could parse
    it" would send the reader to a file to look for something that is not there,
    so this has to read as the live response simply not carrying the value.
    """
    value, errors = grab(
        load, tmp_path, "auth", "SAMLv2ProviderConfiguration",
        body="<script>self.location.href = self.location.href.split('?')[0] "
             "+ '?auth=' + providerName;</script>",
    )
    assert value == "SAMLv2ProviderConfiguration", "it must fall back, not fail"
    assert "is not in the response" in errors
    assert "none of the patterns" not in errors
    assert "gap in the extractor" not in errors


@needs_bash
def test_a_name_that_merely_occurs_inside_a_word_is_not_a_hit(load, tmp_path):
    """`auth` is a substring of `Authentication`, and of much else besides."""
    value, errors = grab(
        load, tmp_path, "auth", "STALE",
        body="<p>Authentication failed</p><!-- authority, authorise, unauthorised -->",
    )
    assert value == "STALE"
    assert "is not in the response" in errors


@needs_bash
def test_the_extractor_gap_warning_is_kept_for_real_gaps(load, tmp_path):
    """A value that is there, named, and still unreadable -- worth a look.

    The quotes do not close, so no pattern can bound the value, but the name is
    plainly sitting in front of one. That is this project's problem to fix, and
    the message says so.
    """
    value, errors = grab(
        load, tmp_path, "csrf_token", "STALE",
        body='{"csrf_token": "' + "x" * 40,
    )
    assert value == "STALE"
    assert "none of the patterns could read its value" in errors
    assert "gap in the extractor" in errors


def test_substituted_strings_are_shell_safe(load):
    """Values live inside double quotes once a variable is interpolated, so any
    other metacharacter in the same string has to be escaped."""
    script, *_ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    for raw in script.splitlines():
        line = raw.strip()
        if not line.startswith(("-H ", "--data-urlencode ", '"http')):
            continue
        # Only the quoted argument matters; the URL line also carries the
        # redirection that saves the status code, with its own $WORK and $?.
        argument = line.split(' > "$WORK')[0].rstrip(" \\")
        if "${" not in argument:
            continue
        # Two deliberate forms: ${VAR} for an extracted value, and
        # ${VAR:?message} for a credential the caller must supply.
        for match in re.finditer(r"(?<!\\)\$(?!\{[A-Z0-9_]+(:\?[^}]*)?\})", argument):
            pytest.fail(f"unescaped $ in {argument!r} at {match.start()}")


def test_steps_save_their_responses_for_extraction(load):
    script, _, spine, _ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    for step in range(1, len(spine) + 1):
        assert f'-D "$WORK/step{step:02d}.headers"' in script
        assert f'-o "$WORK/step{step:02d}.body"' in script


# ------------------------------------------- things a real server complained about


def test_a_post_with_no_body_still_declares_its_length(load):
    """A body-less POST without Content-Length gets HTTP 411 from IIS and
    friends; the browser sent "Content-Length: 0" and so must the replay."""
    entries, graph, _ = load("saml.har")
    bodyless = next(
        i for i, e in enumerate(entries) if e.method == "POST" and not e.postParams
    )
    script = replay.as_curl_script(graph, [bodyless], bodyless)
    assert "-H 'Content-Length: 0'" in script


def test_a_post_with_a_body_does_not_get_a_zero_length_header(load):
    entries, graph, _ = load("saml.har")
    with_body = next(
        i for i, e in enumerate(entries) if e.method == "POST" and e.postParams
    )
    script = replay.as_curl_script(graph, [with_body], with_body)
    assert "-H 'Content-Length: 0'" not in script


def test_get_requests_never_declare_a_body_length(load):
    entries, graph, _ = load("saml.har")
    gets = [i for i, e in enumerate(entries) if e.method == "GET"]
    script = replay.as_curl_script(graph, gets, gets[-1])
    assert "-H 'Content-Length: 0'" not in script


def test_an_incompletely_captured_step_is_not_called_divergent(load):
    """An entry recorded with status 0 has no status to compare against, so
    flagging the replay as divergent over it is noise."""
    entries, graph, _ = load("saml.har")
    aborted = next(i for i, e in enumerate(entries) if e.aborted)
    script = replay.as_curl_script(graph, [aborted], aborted)
    assert "check 01 000" in script
    assert 'if [ "$expected" = "000" ]' in script
    assert "nothing to compare" in script


@needs_bash
def test_the_check_helper_skips_uncaptured_steps(load, tmp_path):
    script, *_ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    helper = re.search(r"^check\(\) \{.*?^\}", script, re.M | re.S)
    assert helper

    (tmp_path / "step01.code").write_text("200")
    (tmp_path / "step02.code").write_text("500")
    harness = tmp_path / "run.sh"
    harness.write_text(
        textwrap.dedent(f"""
        set -uo pipefail
        WORK="{tmp_path}"
        DIVERGED=0
        {helper.group(0)}
        check 01 000 'uncaptured'
        echo "DIVERGED=$DIVERGED"
        check 02 200 'real mismatch'
        echo "DIVERGED=$DIVERGED"
        """)
    )
    result = subprocess.run([BASH, str(harness)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    # the uncaptured step must not set the flag; the genuine mismatch must
    assert result.stdout.count("DIVERGED=0") == 1
    assert "DIVERGED=1" in result.stdout
    assert "nothing to compare" in result.stdout


@needs_bash
def test_grab_handles_either_attribute_order(load, tmp_path):
    """Some pages emit value= before name=."""
    script, *_ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    helper = re.search(r"^grab\(\) \{.*?^\}", script, re.M | re.S)
    assert helper

    (tmp_path / "a.headers").write_text("")
    (tmp_path / "a.body").write_text(
        '<input type="hidden" name="sessionIdentification_Portail" '
        'value="Portail|Portail|843|843||">'
    )
    (tmp_path / "b.headers").write_text("")
    (tmp_path / "b.body").write_text(
        '<input type="hidden" value="Portail|Portail|843|843||" '
        'name="sessionIdentification_Portail">'
    )
    harness = tmp_path / "run.sh"
    harness.write_text(
        textwrap.dedent(f"""
        set -uo pipefail
        {helper.group(0)}
        grab "{tmp_path}/a" sessionIdentification_Portail STALE; echo
        grab "{tmp_path}/b" sessionIdentification_Portail STALE; echo
        """)
    )
    result = subprocess.run([BASH, str(harness)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Portail|Portail|843|843||",
        "Portail|Portail|843|843||",
    ]


@needs_bash
def test_grab_distinguishes_absent_from_unparseable(load, tmp_path):
    """"The field is not in the response" and "the field is there but I cannot
    read it" mean different things and need different answers."""
    script, *_ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    helper = re.search(r"^grab\(\) \{.*?^\}", script, re.M | re.S)
    assert helper

    (tmp_path / "absent.headers").write_text("")
    (tmp_path / "absent.body").write_text("<form><input name='other' value='x'></form>")
    (tmp_path / "odd.headers").write_text("")
    # present, but in a shape none of the patterns match
    (tmp_path / "odd.body").write_text("sessionIdentification_Portail := Portail|843")

    harness = tmp_path / "run.sh"
    harness.write_text(
        textwrap.dedent(f"""
        set -uo pipefail
        {helper.group(0)}
        grab "{tmp_path}/absent" sessionIdentification_Portail CAPTURED; echo
        grab "{tmp_path}/odd" sessionIdentification_Portail CAPTURED; echo
        """)
    )
    result = subprocess.run([BASH, str(harness)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["CAPTURED", "CAPTURED"]

    assert "is not in the response" in result.stderr
    assert "live flow differs from the captured one" in result.stderr
    assert "none of the patterns could read its value" in result.stderr


def test_the_epilogue_explains_a_truncated_transfer(load):
    script, *_ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    assert "curl exited 56" in script
    assert "close_notify" in script


# ------------------------------------------------ credentials stay out of the file


def test_credential_fields_become_environment_variables(load):
    """A browser scrubs password fields on export, so the captured value is a
    placeholder; and where it does not, a real password must not end up in a
    file the user might share."""
    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    spine, _ = graph.spine(target)
    steps = sorted(graph.required_set(spine))
    script = replay.as_curl_script(graph, steps, target, chain=spine)

    assert '--data-urlencode "username=${RT_USERNAME:?set RT_USERNAME}"' in script
    assert '--data-urlencode "password=${RT_PASSWORD:?set RT_PASSWORD}"' in script
    # the captured values must not survive anywhere in the file
    captured = {
        p["value"]
        for node in steps
        for p in graph.entries[node].postParams
        if p["name"] in ("username", "password")
    }
    for value in captured:
        assert value not in script, f"{value!r} was baked into the script"


def test_the_script_says_which_variables_to_set(load):
    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    spine, _ = graph.spine(target)
    steps = sorted(graph.required_set(spine))
    script = replay.as_curl_script(graph, steps, target, chain=spine)
    assert "RT_USERNAME=... RT_PASSWORD=... ./this-script.sh" in script
    assert replay.credential_vars(graph, steps) == ["RT_USERNAME", "RT_PASSWORD"]


@needs_bash
def test_it_refuses_to_run_before_making_any_request(load, tmp_path):
    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    spine, _ = graph.spine(target)
    steps = sorted(graph.required_set(spine))
    path = tmp_path / "chain.sh"
    path.write_text(replay.as_curl_script(graph, steps, target, chain=spine))

    env = {k: v for k, v in os.environ.items() if not k.startswith("RT_")}
    env["TMPDIR"] = str(tmp_path)
    result = subprocess.run(
        [BASH, str(path)], capture_output=True, text=True, timeout=60, env=env
    )
    assert result.returncode != 0
    assert "RT_USERNAME" in result.stderr
    # it must bail before the first curl, not halfway through a login
    assert "step 01: HTTP" not in result.stdout
    # and still clean up after itself
    assert not list(tmp_path.glob("request-tree-*"))


def test_a_chain_without_a_login_needs_no_variables(load):
    entries, graph, _ = load("plain.har")
    target = len(entries) - 1
    spine, _ = graph.spine(target)
    steps = sorted(graph.required_set(spine))
    assert replay.credential_vars(graph, steps) == []
    script = replay.as_curl_script(graph, steps, target, chain=spine)
    assert "RT_" not in script


@needs_bash
def test_a_large_request_body_is_sent_whole(load, tmp_path):
    """A body cut in half is not a smaller request, it is an invalid one.

    Found by a business test against a real app: the request body was taken
    from a 4000-character field meant for display, so a 16 KB JSON payload
    reached the script with its last string unterminated. The server answered
    400 and the step before it looked fine, which is the worst way for this to
    fail -- the replay carried on and the chain's own target still worked,
    because the record it loaded had been stored by the browser earlier.
    """
    blob = "A1b2C3d4" * 3000  # 24 KB, well past the old limit
    raw = json.dumps(
        {
            "log": {
                "version": "1.2",
                "creator": {"name": "synthetic"},
                "pages": [],
                "entries": [
                    {
                        "startedDateTime": "2026-10-20T10:00:00.000+02:00",
                        "time": 5,
                        "request": {
                            "method": "POST",
                            "url": "https://api.test/store",
                            "httpVersion": "HTTP/1.1",
                            "headers": [
                                {
                                    "name": "Content-Type",
                                    "value": "application/json",
                                }
                            ],
                            "cookies": [],
                            "queryString": [],
                            "headersSize": -1,
                            "bodySize": -1,
                            "postData": {
                                "mimeType": "application/json",
                                "text": json.dumps({"ciphertext": blob}),
                            },
                        },
                        "response": {
                            "status": 200,
                            "statusText": "",
                            "httpVersion": "HTTP/1.1",
                            "headers": [],
                            "cookies": [],
                            "content": {
                                "size": 2,
                                "mimeType": "application/json",
                                "text": "{}",
                            },
                            "redirectURL": "",
                            "headersSize": -1,
                            "bodySize": -1,
                        },
                        "cache": {},
                        "timings": {"send": 0, "wait": 3, "receive": 2},
                    }
                ],
            }
        }
    ).encode()

    entries, meta = har.parse(raw)
    assert entries[0].postText and blob in entries[0].postText, "the body was clipped"
    assert not entries[0].postTextTruncated

    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    script = replay.as_curl_script(graph, [0], 0, chain=[0])
    assert blob in script, "the script sends a shortened body"

    # And what it sends has to still be the JSON the server expects, once the
    # shell has finished with the quoting.
    path = tmp_path / "echo.sh"
    body = re.search(r"--data-raw (\".*\"|'.*') \\", script, re.S)
    assert body, script[:400]
    path.write_text(f"set -uo pipefail\nprintf '%s' {body.group(1)}\n")
    done = subprocess.run([BASH, str(path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"ciphertext": blob}


def test_a_body_too_large_even_for_the_generous_cap_is_flagged(monkeypatch):
    """Something has to give at some size; it must not give silently."""
    from app import har as har_module

    monkeypatch.setattr(har_module, "MAX_POST_TEXT", 64)
    entry = {
        "startedDateTime": "2026-10-20T10:00:00.000+02:00",
        "time": 1,
        "request": {
            "method": "POST", "url": "https://api.test/x", "httpVersion": "HTTP/1.1",
            "headers": [], "cookies": [], "queryString": [],
            "headersSize": -1, "bodySize": -1,
            "postData": {"mimeType": "application/json", "text": "x" * 500},
        },
        "response": {
            "status": 200, "statusText": "", "httpVersion": "HTTP/1.1",
            "headers": [], "cookies": [],
            "content": {"size": 0, "mimeType": "application/json", "text": ""},
            "redirectURL": "", "headersSize": -1, "bodySize": -1,
        },
        "cache": {}, "timings": {"send": 0, "wait": 1, "receive": 0},
    }
    raw = json.dumps(
        {"log": {"version": "1.2", "creator": {"name": "s"}, "pages": [], "entries": [entry]}}
    ).encode()
    entries, _ = har.parse(raw)
    assert len(entries[0].postText) == 64
    assert entries[0].postTextTruncated is True


def test_credentials_are_lifted_out_of_a_json_body(load):
    """A JSON login is a login.

    The RT_* variables were only substituted into form-urlencoded bodies, so a
    capture like this produced a script whose header demanded credentials, whose
    guard refused to start without them, and which then sent the captured ones
    anyway -- in a file that same header describes as safe to share.
    """
    raw = json.dumps(
        {
            "log": {
                "version": "1.2",
                "creator": {"name": "synthetic"},
                "pages": [],
                "entries": [
                    {
                        "startedDateTime": "2026-10-20T10:00:00.000+02:00",
                        "time": 5,
                        "request": {
                            "method": "POST",
                            "url": "https://api.test/login",
                            "httpVersion": "HTTP/1.1",
                            "headers": [
                                {"name": "Content-Type", "value": "application/json"}
                            ],
                            "cookies": [],
                            "queryString": [],
                            "headersSize": -1,
                            "bodySize": -1,
                            "postData": {
                                "mimeType": "application/json",
                                "text": '{"username":"alice","password":"hunter2ZZ"}',
                            },
                        },
                        "response": {
                            "status": 200, "statusText": "", "httpVersion": "HTTP/1.1",
                            "headers": [], "cookies": [],
                            "content": {"size": 2, "mimeType": "application/json", "text": "{}"},
                            "redirectURL": "", "headersSize": -1, "bodySize": -1,
                        },
                        "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
                    }
                ],
            }
        }
    ).encode()
    entries, _ = har.parse(raw)
    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    script = replay.as_curl_script(graph, [0], 0, chain=[0])

    assert "hunter2ZZ" not in script and "alice" not in script
    assert "${RT_USERNAME}" in script and "${RT_PASSWORD}" in script
    # And the script still refuses to start without them, explaining each.
    assert "need RT_USERNAME " in script and "need RT_PASSWORD " in script
    assert "the account name you sign in to" in script
    assert "always asked for" in script
    # Which password: the site, the sign-in page, the field, and its account.
    flat = " ".join(script.split())   # explanations are wrapped
    assert "the password you sign in to api.test with" in flat
    assert "the sign-in form at https://api.test/login" in flat
    assert "It goes with RT_USERNAME" in flat


def test_the_sign_in_page_is_named_without_its_query():
    """The page a person would type into -- the Referer -- minus any flow id."""
    from types import SimpleNamespace

    entry = SimpleNamespace(
        url="https://cas.test/cas/login?service=x",
        reqHeaders=[{"name": "Referer",
                     "value": "https://cas.test/cas/login;jsessionid=ABC?execution=e1s1"}],
    )
    assert replay._sign_in_page(entry) == "https://cas.test/cas/login"


def _minted_capture() -> bytes:
    """A store/load pair linked by an identifier the page generated itself."""
    minted = "0e7afd2a188cf11162498fb43449228ec76d4996d2540829a"

    def entry(url, post, body):
        return {
            "startedDateTime": "2026-10-20T10:00:00.000+02:00", "time": 5,
            "request": {
                "method": "POST", "url": url, "httpVersion": "HTTP/1.1",
                "headers": [{"name": "Content-Type", "value": "application/json"}],
                "cookies": [], "queryString": [], "headersSize": -1, "bodySize": -1,
                "postData": {"mimeType": "application/json", "text": post},
            },
            "response": {
                "status": 200, "statusText": "", "httpVersion": "HTTP/1.1",
                "headers": [], "cookies": [],
                "content": {"size": len(body), "mimeType": "application/json", "text": body},
                "redirectURL": "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
        }

    return minted, json.dumps({"log": {"version": "1.2", "creator": {"name": "s"},
        "pages": [], "entries": [
            entry("https://app.test/api/store",
                  '{"session_id":"%s","ciphertext":"abcdefghijklmnop"}' % minted,
                  '{"status":"ok"}'),
            entry("https://app.test/api/load",
                  '{"session_id":"%s"}' % minted,
                  '{"ciphertext":"abcdefghijklmnop"}'),
        ]}}).encode()


def test_a_minted_identifier_is_never_written_into_the_script():
    """It is a bearer value, so the script must not become a credential.

    An identifier the page generated is usually all that stands between someone
    and the record it names -- no password involved. Carrying the captured one
    as a default would make a file that looks like a harmless script into a key
    to that record, for anyone it is ever shared with.
    """
    minted, raw = _minted_capture()
    entries, _ = har.parse(raw)
    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    spine, _ = graph.spine(1)
    script = replay.as_curl_script(graph, sorted(graph.required_set(spine)), 1, chain=spine)

    assert minted not in script, "the captured identifier is in the script"
    # Required, with no default to fall back on.
    assert "need RT_SESSION_ID " in script
    assert "${RT_SESSION_ID:-" not in script
    # And both steps read the one variable, so they cannot disagree.
    assert script.count("${RT_SESSION_ID}") == 2
    # The explanation has to say what the value is and why it is not here, or
    # the next reader cannot tell what to supply and just adds the default back.
    flat = " ".join(script.split())
    assert "value your own browser produced" in flat
    assert "enough on its own to read" in flat
    # Where to get the real one comes first; generating is the conditional case.
    assert "Where to find it" in flat
    assert "look under Storage" in flat
    assert "only if it is random rather than derived" in flat
    assert "openssl rand -hex" in flat


@needs_bash
def test_a_missing_minted_identifier_stops_the_run_before_the_first_request(tmp_path):
    """And an empty one counts as missing.

    Failing late here is worse than failing late on a password: a store step
    would have written a record under an identifier nothing else in the run
    agrees about.
    """
    minted, raw = _minted_capture()
    entries, _ = har.parse(raw)
    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    spine, _ = graph.spine(1)
    path = tmp_path / "chain.sh"
    path.write_text(
        replay.as_curl_script(graph, sorted(graph.required_set(spine)), 1, chain=spine)
    )

    environment = {**os.environ, "TMPDIR": str(tmp_path)}
    environment.pop("RT_SESSION_ID", None)
    for label, extra in (("unset", {}), ("empty", {"RT_SESSION_ID": ""})):
        done = subprocess.run(
            [BASH, str(path)], capture_output=True, text=True,
            env={**environment, **extra}, timeout=30,
        )
        assert done.returncode == 1, f"{label}: exited {done.returncode}"
        assert "RT_SESSION_ID" in done.stderr
        # Nothing was sent, and nothing was left behind.
        assert "step 01" not in done.stdout, f"{label}: a request was made anyway"
        assert not list(tmp_path.glob("request-tree-*")), f"{label}: workspace left"


def test_a_minted_url_stays_inline_while_an_opaque_identifier_is_demanded():
    """Not everything a page mints is a capability.

    A CAS `service=` or a return path names a public endpoint, travels in
    redirects, and grants nothing to whoever reads it -- so making the operator
    retype one would be friction with no benefit. An opaque identifier is the
    other case: it only became a candidate by being long and high-entropy, and
    one of those usually opens a record on its own.

    So the test is on shape, and the default is the careful one: a URL or path
    stays inline, anything else has to be supplied.
    """
    service = "https://sp.example.org/Shibboleth.sso/Login?target=%2Fsecure"
    opaque = "0e7afd2a188cf11162498fb43449228ec76d4996d2540829a"

    def entry(url, post):
        return {
            "startedDateTime": "2026-10-20T10:00:00.000+02:00", "time": 5,
            "request": {
                "method": "POST", "url": url, "httpVersion": "HTTP/1.1",
                "headers": [{"name": "Content-Type", "value": "application/json"}],
                "cookies": [], "queryString": [], "headersSize": -1, "bodySize": -1,
                "postData": {"mimeType": "application/json", "text": post},
            },
            "response": {
                "status": 200, "statusText": "", "httpVersion": "HTTP/1.1",
                "headers": [], "cookies": [],
                "content": {"size": 2, "mimeType": "application/json", "text": "{}"},
                "redirectURL": "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
        }

    body = '{"service":"%s","session_id":"%s"}' % (service, opaque)
    raw = json.dumps({"log": {"version": "1.2", "creator": {"name": "s"}, "pages": [],
        "entries": [entry("https://app.test/a", body), entry("https://app.test/b", body)]}}).encode()
    entries, _ = har.parse(raw)
    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    spine, _ = graph.spine(1)
    script = replay.as_curl_script(graph, sorted(graph.required_set(spine)), 1, chain=spine)

    # Both are real dependencies, and both are reported as such.
    kinds = [e.kind for edges in graph.edges_of(1).values() for e in edges]
    assert kinds.count("client-value") == 2, kinds

    # The URL is carried; the identifier is demanded.
    assert service in script
    assert opaque not in script
    assert "need RT_SESSION_ID " in script
    assert "RT_SERVICE" not in script
    assert re.search(r"\$\{RT_[A-Z0-9_]+:-", script) is None, "nothing may be defaulted"


def _first_use_before_assignment(script: str) -> list[str]:
    """Variables the script reads before it sets them.

    The script runs under `set -u`, so one of these aborts it at that line --
    before any request is made and before anything is printed. A reader sees a
    silent 48-second run and a report saying none of the steps happened, which
    says nothing at all about the cause. Hence a structural check rather than a
    behavioural one: it holds for every capture, not just the ones with a live
    server to try.
    """
    #: Set by the script's own preamble, or read from the environment.
    preset = {"WORK", "JAR", "CLEANED", "DIVERGED", "TMPDIR", "KEEP_RESPONSES", "PATH"}
    assigned: dict[str, int] = {}
    problems = []
    for number, line in enumerate(script.splitlines()):
        for name in re.findall(r"^([A-Z][A-Z0-9_]*)=", line):
            assigned.setdefault(name, number)
        for name in re.findall(r"\$\{([A-Z][A-Z0-9_]*)[}:]", line):
            if name in preset or name.startswith("RT_"):
                continue
            # A variable may legitimately appear on the line that assigns it
            # (`X="$(grab ...)"`, `echo "X=${X}"` right after).
            if name not in assigned or assigned[name] > number:
                problems.append(f"{name} read at line {number + 1}")
    return problems


def test_no_variable_is_read_before_the_step_that_sets_it(load):
    """A sweep over every synthetic topology.

    Worth being honest about its reach: none of these fixtures happens to
    contain the shape that caused the bug -- a value carried through a flow and
    re-extracted partway along -- so this sweep passes with the bug present. It
    is here to catch future regressions across shapes, and the two tests that
    actually have teeth are `test_a_value_produced_late_stays_literal_in_the_
    steps_before_it` below, built to contain it, and the real-capture test,
    where it occurs naturally.
    """
    for name in ("saml.har", "oauth.har", "form.har", "plain.har", "chrome.har"):
        entries, graph, _ = load(name)
        for target in range(len(entries)):
            spine, _ = graph.spine(target)
            script = replay.as_curl_script(
                graph, sorted(graph.required_set(spine)), target, chain=spine
            )
            assert _first_use_before_assignment(script) == [], (
                f"{name} target #{target}: {_first_use_before_assignment(script)}"
            )


def test_a_value_produced_late_stays_literal_in_the_steps_before_it():
    """Which is the right answer there: nothing could have produced it yet.

    Step 1 sends the value, and step 2's response is where the chain can first
    re-extract it. Step 1 therefore keeps the captured literal, and only step 3
    onwards reads the variable.
    """
    shared = "/portal/return/path-9f3a1b7c4d2e8f06"
    token = "ST-ticket-9f3a1b7c4d2e8f06a1b7"

    def entry(url, status, *, body="", resp=None):
        return {
            "startedDateTime": "2026-10-20T10:00:00.000+02:00", "time": 5,
            "request": {
                "method": "GET", "url": url, "httpVersion": "HTTP/1.1",
                "headers": [], "cookies": [],
                "queryString": [], "headersSize": -1, "bodySize": -1,
            },
            "response": {
                "status": status, "statusText": "", "httpVersion": "HTTP/1.1",
                "headers": list(resp or []), "cookies": [],
                "content": {"size": len(body), "mimeType": "text/html", "text": body},
                "redirectURL": "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
        }

    raw = json.dumps({"log": {"version": "1.2", "creator": {"name": "s"}, "pages": [],
        "entries": [
            # step 1 already carries the value, long before anything produces it
            entry(f"https://sp.test/start?refUrl={shared}", 302,
                  resp=[{"name": "Location", "value": "https://idp.test/authn"}]),
            # step 2's response is the first place it can be re-extracted from
            entry("https://idp.test/authn", 302,
                  resp=[{"name": "Location",
                         "value": f"https://sp.test/cb?refUrl={shared}&ticket={token}"}]),
            entry(f"https://sp.test/cb?refUrl={shared}&ticket={token}", 200,
                  body="<html>done</html>"),
        ]}}).encode()

    entries, _ = har.parse(raw)
    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    spine, _ = graph.spine(2)
    script = replay.as_curl_script(
        graph, sorted(graph.required_set(spine)), 2, chain=spine
    )

    assert _first_use_before_assignment(script) == []
    step_one = script.split("# --- step 2/")[0]
    assert shared in step_one, "step 1 must keep the captured literal"
    assert "REFURL" not in step_one, "step 1 cannot read a variable set later"


@needs_bash
def test_every_value_the_script_asks_for_is_explained_where_it_fails(load, tmp_path):
    """A name is not an instruction.

    "password" explains itself; "session_id" does not, and the two obvious
    guesses about it -- that it is a secret you were issued, or that it is fixed
    -- are both wrong. So each value carries its explanation, and the
    explanation is what you see at the moment it is missing, rather than buried
    in a comment you would only read if you already knew to look.
    """
    entries, graph, _ = load("form.har")
    target = len(entries) - 1
    spine, _ = graph.spine(target)
    script = replay.as_curl_script(
        graph, sorted(graph.required_set(spine)), target, chain=spine
    )

    declared = re.findall(r"^need (RT_[A-Z0-9_]+) ", script, re.M)
    assert declared, "this chain signs in, so it must ask for something"

    path = tmp_path / "chain.sh"
    path.write_text(script)
    environment = {k: v for k, v in os.environ.items() if not k.startswith("RT_")}
    environment["TMPDIR"] = str(tmp_path)
    done = subprocess.run(
        [BASH, str(path)], capture_output=True, text=True, env=environment, timeout=30
    )

    assert done.returncode == 1
    # Every one is reported, not just the first: finding out one per run against
    # a remote server wastes an afternoon.
    for variable in declared:
        assert f"missing: {variable}" in done.stderr, variable
    # Each with something to act on, not just its name.
    body = done.stderr.split("missing: ")[1:]
    for chunk in body:
        assert len(chunk.strip().splitlines()) > 1, f"no explanation: {chunk[:60]}"
    assert "Nothing has been sent yet." in done.stderr
    assert "step 01" not in done.stdout


def test_an_explanation_names_the_step_that_establishes_a_minted_value():
    """The fact that makes a minted identifier usable: it does not pre-exist."""
    minted, raw = _minted_capture()
    entries, _ = har.parse(raw)
    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    spine, _ = graph.spine(1)
    steps = sorted(graph.required_set(spine))
    notes = dict(replay.input_notes(graph, steps, replay._Bindings(graph, steps)))

    # The explanation is wrapped to stay readable when indented, so match
    # against it with the line breaks collapsed.
    note = " ".join(notes["RT_SESSION_ID"].split())
    assert "value your own browser produced" in note
    # The real one first: it is in the capture, and in the browser's storage.
    assert "select the request at step 1 in request-tree" in note, note
    assert "local storage, session storage, cookies, IndexedDB" in note
    # Generating one is offered, but only with the condition attached -- a value
    # hashed from the credentials identifies the user, and a random replacement
    # would reach a record belonging to nobody.
    assert "only if it is random rather than derived" in note
    assert "hash of your username and password" in note
    assert "step 1 (POST /api/store)" in note, note
    assert "openssl rand -hex" in note
    assert minted not in note, "the explanation leaks the value it is protecting"
    # And the order matters: where to get the real one, before how to invent one.
    assert note.index("Where to find it") < note.index("only if it is random")


# ------------------------------------------- nothing tied to the capture's session


CAPTURED_JSESSIONID = "219F374EF636BDB8F27A1F8D7C949191"


def _session_capture(base: str) -> bytes:
    """A Tomcat-style hop: a redirect to a URL carrying a fresh jsessionid.

    The browser followed it, so the capture records the target URL with the
    session id baked into its path -- which is exactly what a replay must not
    repeat: it was issued to the person who made the capture, once.
    """
    def entry(url, status, *, location=None, set_cookie=None, body="", referer=None):
        headers = []
        if location:
            headers.append({"name": "Location", "value": location})
        if set_cookie:
            headers.append({"name": "Set-Cookie", "value": set_cookie})
        return {
            "startedDateTime": "2026-11-15T10:00:00.000+01:00", "time": 5,
            "request": {
                "method": "GET", "url": url, "httpVersion": "HTTP/1.1",
                "headers": [{"name": "Referer", "value": referer}] if referer else [],
                "cookies": [], "queryString": [], "headersSize": -1, "bodySize": -1,
            },
            "response": {
                "status": status, "statusText": "", "httpVersion": "HTTP/1.1",
                "headers": headers, "cookies": [],
                "content": {"size": len(body), "mimeType": "text/html", "text": body},
                "redirectURL": location or "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
        }

    target = f"{base}/notes;jsessionid={CAPTURED_JSESSIONID}"
    return json.dumps({"log": {"version": "1.2", "creator": {"name": "s"}, "pages": [],
        "entries": [
            entry(f"{base}/start", 302, location=target,
                  set_cookie=f"JSESSIONID={CAPTURED_JSESSIONID}; Path=/"),
            entry(target, 200, body="<html>your marks</html>", referer=f"{base}/start"),
        ]}}).encode()


def _script_for(raw: bytes, target: int) -> str:
    entries, _ = har.parse(raw)
    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    spine, _ = graph.spine(target)
    return replay.as_curl_script(graph, sorted(graph.required_set(spine)), target, chain=spine)


def test_a_session_id_in_a_redirect_target_is_never_written_into_the_script():
    """`;jsessionid=...` in a URL is a session the server issued to one person.

    The browser reached that URL by following a redirect, so the replay follows
    the live redirect too, and the captured id appears nowhere -- not in a
    request, not in a `check` label, not in a comment.
    """
    script = _script_for(_session_capture("https://notes.test"), 1)
    assert CAPTURED_JSESSIONID not in script
    assert 'URL_02="$(location "$WORK/step01" "$URL_01")"' in script
    assert "check 02 200 'GET /notes'" in script


def test_a_referer_naming_an_earlier_step_repeats_where_that_step_really_went():
    """The captured Referer carries the earlier page's flow id along with it."""
    script = _script_for(_session_capture("https://notes.test"), 1)
    assert '-H "Referer: ${URL_01}"' in script


@needs_bash
@pytest.mark.skipif(shutil.which("curl") is None, reason="needs curl")
def test_the_redirect_is_followed_live_against_a_server_that_rotates_the_session(tmp_path):
    """The behaviour, not just the text: only the *fresh* session id is accepted.

    The server below issues a new jsessionid on every run and refuses any other,
    which is what a real one does once the captured session has expired -- or
    for anyone who is not the person who made the capture.
    """
    import secrets
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    fresh = secrets.token_hex(16).upper()
    seen: dict = {}

    class Tomcat(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", f"/notes;jsessionid={fresh}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            seen["path"] = self.path
            ok = self.path == f"/notes;jsessionid={fresh}"
            body = b"<html>your marks</html>" if ok else b"session expired"
            self.send_response(200 if ok else 403)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Tomcat)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        path = tmp_path / "chain.sh"
        path.write_text(_script_for(_session_capture(base), 1))
        done = subprocess.run(
            [BASH, str(path)], capture_output=True, text=True, timeout=60,
            env={**os.environ, "TMPDIR": str(tmp_path)},
        )
    finally:
        server.shutdown()
        server.server_close()

    assert seen["path"] == f"/notes;jsessionid={fresh}", seen
    assert "step 02: HTTP 200" in done.stdout, done.stdout + done.stderr
    assert CAPTURED_JSESSIONID not in seen["path"]


def test_a_session_bound_value_is_never_a_fallback_but_a_fixed_name_can_be(load):
    """A captured ticket or CSRF token in a fallback is still a hardcoded one.

    It is in the file, it only ever worked for whoever made the capture, and
    only that day. A URL or a name the site chose is the same for everyone,
    so it may still stand in when a live response does not give it up.
    """
    script, *_ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    grabs = re.findall(r'^\w+="\$\(grab "\$WORK/step\d+" (\S+) (\S+) (RT_\w+)\)"', script, re.M)
    assert grabs, "this chain re-extracts values"
    for name, fallback, override in grabs:
        literal = fallback.strip("'")
        assert literal == "" or replay._is_fixed_value(literal), (name, literal)
        assert override == replay._env_name(name)


def test_what_counts_as_fixed():
    """The values the real captures hold, each on the side it belongs on."""
    fixed = [
        "SAMLv2ProviderConfiguration", "_shib_idp_rememberConsent",
        "/uPortal/f/Etud-Accueil/normal/render.uP", "https://si-etudiants.imtbs-tsp.eu",
    ]
    session_bound = [
        "ST-6918490-BKETYhtQ2wJJ-vgRleDC6dOvrPI-cas6",       # CAS ticket
        "_931b4b3799a797d10dec5879b78b8be45b636c03",         # Shibboleth CSRF
        CAPTURED_JSESSIONID,                                 # Tomcat session
        "e1s4",                                              # Spring Webflow state
        "996cd155-7b73-4ae1-9c02-6604ef38ffea_ZXlKaGJHY2",   # CAS execution
        "PHNhbWxwOkF1dGhuUmVxdWVzdCBJRD0i",                   # SAML message
        "Portail|Portail|843|843||",                         # carries the user's group
    ]
    assert [v for v in fixed if not replay._is_fixed_value(v)] == []
    assert [v for v in session_bound if replay._is_fixed_value(v)] == []


@needs_bash
def test_a_value_the_live_response_lacks_is_not_replaced_by_the_captured_one(load, tmp_path):
    """No silent stale value: say so, say how to supply one, and count it."""
    helper = grab_helper(load)
    (tmp_path / "r.headers").write_text("")
    (tmp_path / "r.body").write_text("<html>no token here</html>")

    def run(extra_env):
        harness = tmp_path / "run.sh"
        harness.write_text(
            f"set -uo pipefail\n{helper}\nMISSING_LIVE=0\n"
            f'v="$(grab "{tmp_path}/r" csrf_token \'\' RT_CSRF_TOKEN)"\n'
            'printf "[%s]" "$v"\n'
        )
        return subprocess.run(
            [BASH, str(harness)], capture_output=True, text=True,
            env={**{k: v for k, v in os.environ.items() if k != "RT_CSRF_TOKEN"}, **extra_env},
        )

    without = run({})
    assert without.stdout == "[]", "a session-bound value must not be invented"
    assert "No captured value is sent in its place" in without.stderr
    assert "RT_CSRF_TOKEN=..." in without.stderr

    supplied = run({"RT_CSRF_TOKEN": "csrf-supplied-by-hand"})
    assert supplied.stdout == "[csrf-supplied-by-hand]"
    assert "Using RT_CSRF_TOKEN, as supplied" in supplied.stderr


def test_session_state_is_scrubbed_from_comments_and_labels():
    assert replay._scrub("GET /MesNotes;jsessionid=ABC123") == "GET /MesNotes"
    assert replay._scrub("Referer: https://idp.test/SSO?execution=e1s4") == "Referer: https://idp.test/SSO"
    assert replay._scrub("HTTP 302 Location") == "HTTP 302 Location"


def test_a_short_id_is_swapped_only_where_it_is_that_parameters_value():
    """`groupe=843` becomes the live group; `18435` and `x=843` stay untouched."""
    import urllib.parse as up

    def entry(url, body=""):
        return {
            "startedDateTime": "2026-11-15T10:00:00.000+01:00", "time": 5,
            "request": {
                "method": "GET", "url": url, "httpVersion": "HTTP/1.1", "headers": [],
                "cookies": [], "headersSize": -1, "bodySize": -1,
                "queryString": [{"name": k, "value": v}
                                for k, v in up.parse_qsl(up.urlsplit(url).query)],
            },
            "response": {
                "status": 200, "statusText": "", "httpVersion": "HTTP/1.1", "headers": [],
                "cookies": [], "content": {"size": len(body), "mimeType": "text/html", "text": body},
                "redirectURL": "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
        }

    raw = json.dumps({"log": {"version": "1.2", "creator": {"name": "s"}, "pages": [], "entries": [
        entry("https://portal.test/Bandeau.aspx", "<script>var IdGroupe = 843;</script>"),
        entry("https://portal.test/menu?groupe=843&room=18435&x=843"),
    ]}}).encode()
    script = _script_for(raw, 1)

    assert 'IDGROUPE="$(grab "$WORK/step01" IdGroupe \'\' RT_IDGROUPE)"' in script
    url = next(line for line in script.splitlines() if line.startswith("URL_02="))
    assert "groupe=${IDGROUPE}" in url
    assert "room=18435" in url and "x=843" in url, url


@needs_bash
def test_the_short_id_grab_reads_a_script_assignment(load, tmp_path):
    """`var IdGroupe = 843;` has no quotes and no `name=` field shape."""
    value, _ = grab(load, tmp_path, "IdGroupe", "''",
                    body="<script>var IdGroupe = 777; var other = 1;</script>")
    assert value == "777"
    value, _ = grab(load, tmp_path, "CurrentGroupId", "''",
                    body="Op.CurrentCulture='fr-FR';Op.CurrentGroupId='777';")
    assert value == "777"


def _fingerprint_capture(fingerprint: str) -> bytes:
    def entry(url, post):
        return {
            "startedDateTime": "2026-11-15T10:00:00.000+01:00", "time": 5,
            "request": {
                "method": "POST", "url": url, "httpVersion": "HTTP/1.1",
                "headers": [{"name": "Content-Type", "value": "application/x-www-form-urlencoded"}],
                "cookies": [], "queryString": [], "headersSize": -1, "bodySize": -1,
                "postData": {"mimeType": "application/x-www-form-urlencoded",
                             "text": "&".join(f"{k}={v}" for k, v in post),
                             "params": [{"name": k, "value": v} for k, v in post]},
            },
            "response": {
                "status": 302, "statusText": "", "httpVersion": "HTTP/1.1", "headers": [],
                "cookies": [], "content": {"size": 0, "mimeType": "text/html", "text": ""},
                "redirectURL": "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
        }
    return json.dumps({"log": {"version": "1.2", "creator": {"name": "s"}, "pages": [],
        "entries": [entry("https://cas.test/login", [
            ("username", "someone"), ("password", "x"), ("_eventId", "submit"),
            ("deviceFingerprint", fingerprint)])]}}).encode()


def test_an_untraced_device_value_is_sent_empty_unless_supplied():
    """A fingerprint the page computed belongs to the capturing browser.

    Nothing in the capture produced it, so there is nothing to re-extract; the
    captured one is somebody's device. Empty is what a browser with JavaScript
    off sends; anyone who needs it can still supply one.
    """
    fingerprint = "4233726908"
    script = _script_for(_fingerprint_capture(fingerprint), 0)
    assert fingerprint not in script
    assert '"deviceFingerprint=${RT_DEVICEFINGERPRINT:-}"' in script
    header = script.split("set -uo pipefail")[0]
    assert "RT_DEVICEFINGERPRINT" in header and 'body "deviceFingerprint"' in header
    # Optional, so it never blocks a run the way a required input does.
    assert "need RT_DEVICEFINGERPRINT" not in script


@needs_bash
def test_an_optional_value_is_used_when_supplied_and_empty_otherwise(tmp_path):
    """Under `set -u`, an unset optional value must not abort the script."""
    script = _script_for(_fingerprint_capture("4233726908"), 0)
    line = next(l for l in script.splitlines() if "deviceFingerprint=" in l and "--data" in l)
    flag = line.strip().rstrip("\\").strip()
    probe = tmp_path / "probe.sh"
    probe.write_text(f"set -u\nprintf '[%s]' {flag.split(' ', 1)[1]}\n")
    env = {k: v for k, v in os.environ.items() if k != "RT_DEVICEFINGERPRINT"}
    unset = subprocess.run([BASH, str(probe)], capture_output=True, text=True, env=env)
    assert unset.returncode == 0 and unset.stdout == "[deviceFingerprint=]", unset.stderr
    given = subprocess.run([BASH, str(probe)], capture_output=True, text=True,
                           env={**env, "RT_DEVICEFINGERPRINT": "mine"})
    assert given.stdout == "[deviceFingerprint=mine]"


def test_a_long_untraced_value_is_payload_and_still_sent():
    """24 KB of ciphertext is what the request is for, not an identifier."""
    blob = "A1b2C3d4" * 3000
    script = _script_for(_fingerprint_capture(blob), 0)
    assert blob in script
    assert "RT_DEVICEFINGERPRINT" not in script
    assert 'body "deviceFingerprint"' in script.split("set -uo pipefail")[0]


# ------------------------------- values carried inside other URLs, and their scope


def _raw_query(url: str) -> list[dict]:
    """queryString as Firefox records it: split, but left percent-encoded."""
    query = url.partition("?")[2]
    return [
        {"name": part.partition("=")[0], "value": part.partition("=")[2]}
        for part in query.split("&") if part
    ]


def _django_cas_capture(base: str) -> bytes:
    """A Django site behind CAS, shaped like the one where this broke.

    The site's own URL rides along, percent-encoded, in `next=` -- and every
    page of the site starts with that same URL. The capture holds stale values.
    """
    from urllib.parse import quote

    home = f"{base}/"
    nxt = quote(home, safe="")

    def entry(method, url, status, *, location=None, body="", post=None, cookie=None,
              sends=None):
        headers = [{"name": "Location", "value": location}] if location else []
        if cookie:
            headers.append({"name": "Set-Cookie", "value": cookie})
        request = {
            "method": method, "url": url, "httpVersion": "HTTP/1.1", "headers": [],
            "cookies": [{"name": "sessionid", "value": sends}] if sends else [],
            "queryString": _raw_query(url), "headersSize": -1, "bodySize": -1,
        }
        if post:
            request["headers"] = [{"name": "Content-Type", "value": "application/x-www-form-urlencoded"}]
            request["postData"] = {"mimeType": "application/x-www-form-urlencoded",
                                   "text": "&".join(f"{k}={v}" for k, v in post),
                                   "params": [{"name": k, "value": v} for k, v in post]}
        return {
            "startedDateTime": "2026-11-17T10:00:00.000+01:00", "time": 5, "request": request,
            "response": {
                "status": status, "statusText": "", "httpVersion": "HTTP/1.1",
                "headers": headers, "cookies": [],
                "content": {"size": len(body), "mimeType": "text/html", "text": body},
                "redirectURL": location or "", "headersSize": -1, "bodySize": -1,
            },
            "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
        }

    login = f"{base}/accounts/login/?next={nxt}"
    cas = f"{base}/cas/login?service={quote(login, safe='')}"
    back = f"{base}/accounts/login/?next={nxt}&ticket=ST-stale-6918490-BKETYhtQ2wJJ"
    return json.dumps({"log": {"version": "1.2", "creator": {"name": "Firefox"}, "pages": [],
        "entries": [
            entry("GET", home, 302, location=login),
            entry("GET", login, 302, location=cas),
            entry("GET", cas, 200,
                  body='<form><input name="execution" value="EXEC-stale-9f3a1b7c4d2e8f06a1"></form>'),
            entry("POST", cas, 302, location=back,
                  post=[("username", "someone"), ("password", "x"),
                        ("execution", "EXEC-stale-9f3a1b7c4d2e8f06a1")]),
            entry("GET", back, 302, location=home, cookie="sessionid=stale-session; Path=/"),
            entry("GET", home, 200, body="<html>home</html>", sends="stale-session"),
            entry("GET", f"{base}/etudiants/", 200, body="<html>your absences</html>",
                  sends="stale-session"),
        ]}}).encode()


@needs_bash
def test_grab_decodes_a_value_read_from_a_query_string(load, tmp_path):
    """`next=https%3A%2F%2F...` is a URL; the encoding belongs to the query."""
    value, _ = grab(load, tmp_path, "next", "''",
                    headers="Location: https://site.test/accounts/login/?next=https%3A%2F%2Fsite.test%2F&ticket=ST-1\r\n")
    assert value == "https://site.test/"


def test_a_fixed_value_is_swapped_only_in_the_requests_that_depend_on_it():
    """The site's own URL is in nearly every request; most never depended on it.

    The real failure: `next` carried the site's base URL, the script extracted
    it, and every later page was rebuilt as `${NEXT}etudiants/` -- from a
    variable those pages had nothing to do with.
    """
    script = _script_for(_django_cas_capture("https://site.test"), 6)
    urls = [line for line in script.splitlines() if re.match(r"URL_\d+=", line)]
    assert re.fullmatch(r"URL_\d+=https://site\.test/etudiants/", urls[-1]), urls[-1]
    assert "${NEXT}" not in script


def test_a_value_carried_encoded_gets_an_encoded_twin():
    """Where a request held a value percent-encoded, it gets it encoded again."""
    from urllib.parse import quote

    token = "rt-9f3a/1b7c+4d2e=8f06"   # reserved characters, so encoding shows
    raw = quote(token, safe="")

    def entry(url, body=""):
        return {
            "startedDateTime": "2026-11-17T10:00:00.000+01:00", "time": 5,
            "request": {"method": "GET", "url": url, "httpVersion": "HTTP/1.1", "headers": [],
                        "cookies": [], "queryString": _raw_query(url),
                        "headersSize": -1, "bodySize": -1},
            "response": {"status": 200, "statusText": "", "httpVersion": "HTTP/1.1",
                         "headers": [], "cookies": [],
                         "content": {"size": len(body), "mimeType": "application/json", "text": body},
                         "redirectURL": "", "headersSize": -1, "bodySize": -1},
            "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2},
        }

    capture = json.dumps({"log": {"version": "1.2", "creator": {"name": "s"}, "pages": [], "entries": [
        entry("https://app.test/start", json.dumps({"relay": token})),
        entry(f"https://app.test/cb?relay={raw}"),
    ]}}).encode()
    script = _script_for(capture, 1)
    assert 'RELAY_ENC="$(urlencode "${RELAY}")"' in script
    assert "relay=${RELAY_ENC}" in script
    assert raw not in script and token not in script


@needs_bash
def test_urlencode_matches_what_the_browser_sent(tmp_path):
    from app import replay as module
    helper = re.search(r"^urlencode\(\) \{.*?^\}", module._GRAB, re.M | re.S).group(0)
    probe = tmp_path / "enc.sh"
    probe.write_text(f"{helper}\nurlencode \"$1\"\n")
    done = subprocess.run([BASH, str(probe), "https://site.test/a b?x=1&é"],
                          capture_output=True, text=True)
    from urllib.parse import quote
    assert done.stdout == quote("https://site.test/a b?x=1&é", safe="-._~")


@needs_bash
@pytest.mark.skipif(shutil.which("curl") is None, reason="needs curl")
def test_the_django_cas_flow_replays_to_the_page_behind_the_login(tmp_path):
    """The bug end to end: `curl: (3) URL rejected: Bad hostname` on every page
    after the login, against a stand-in that issues fresh values every run."""
    import secrets
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, quote, urlsplit

    fresh = {"exec": "EXEC-" + secrets.token_hex(12), "ticket": "ST-" + secrets.token_hex(12),
             "session": secrets.token_hex(16)}
    hits: list[str] = []

    class Site(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body=b"", headers=()):
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def signed_in(self):
            return f"sessionid={fresh['session']}" in (self.headers.get("Cookie") or "")

        def do_GET(self):
            hits.append(self.path)
            base = f"http://{self.headers['Host']}"
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            nxt = quote(f"{base}/", safe="")
            if url.path == "/" and not self.signed_in():
                return self.reply(302, headers=[("Location", f"/accounts/login/?next={nxt}")])
            if url.path == "/accounts/login/" and "ticket" not in query:
                service = quote(f"{base}/accounts/login/?next={nxt}", safe="")
                return self.reply(302, headers=[("Location", f"{base}/cas/login?service={service}")])
            if url.path == "/accounts/login/":
                ok = query["ticket"][0] == fresh["ticket"]
                return self.reply(302 if ok else 403, headers=[
                    ("Location", query["next"][0]),
                    ("Set-Cookie", f"sessionid={fresh['session']}; Path=/"),
                ] if ok else [])
            if url.path == "/cas/login":
                body = f'<form><input name="execution" value="{fresh["exec"]}"></form>'
                return self.reply(200, body.encode())
            if url.path in ("/", "/etudiants/") and self.signed_in():
                return self.reply(200, b"<html>your absences</html>")
            return self.reply(403)

        def do_POST(self):
            base = f"http://{self.headers['Host']}"
            form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            service = parse_qs(urlsplit(self.path).query)["service"][0]
            if form.get("execution", [""])[0] != fresh["exec"]:
                return self.reply(403)
            return self.reply(302, headers=[("Location", f"{service}&ticket={fresh['ticket']}")])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        path = tmp_path / "chain.sh"
        path.write_text(_script_for(_django_cas_capture(base), 6))
        done = subprocess.run(
            [BASH, str(path)], capture_output=True, text=True, timeout=60,
            env={**os.environ, "TMPDIR": str(tmp_path), "RT_USERNAME": "u", "RT_PASSWORD": "p"},
        )
    finally:
        server.shutdown()
        server.server_close()

    assert "Bad hostname" not in done.stderr, done.stderr
    assert re.search(r"step \d+: HTTP 200 GET /etudiants/", done.stdout), done.stdout + done.stderr
    assert "/etudiants/" in hits


# ------------------------------------------- Moodle: RelayState and its two sources


IDP_HASH = "0123456789abcdef0123456789abcdef"


#: Other institutions on the same login page. The capture picked none of them.
OTHER_IDPS = ("6463c2922421f7adc4151fc657e5c78b", "f96d8fe7d00a51089948bde71d6f9cc2")


def _idp_links(base: str, hashes) -> str:
    return "".join(
        f'<a class="btn" href="{base}/auth/saml2/login.php?wants=x&amp;idp={h}&amp;passive=off">'
        f"Log in with {h[:4]}</a>"
        for h in hashes
    )


def _moodle_capture(base: str) -> bytes:
    """Moodle's SAML login, as it broke.

    The login page only *links* to the SP's login URL; that same URL rides
    through the IdP as RelayState and comes back in the IdP's auto-post form.
    Two responses hold the value; only the second names it RelayState.
    """
    from urllib.parse import quote

    sp_login = f"{base}/auth/saml2/login.php?wants=x&idp={IDP_HASH}&passive=off"
    sso = f"{base}/idp/SSO?SAMLRequest=fVJNb4MwDL3vV-stale-9f3a1b7c&RelayState={quote(sp_login, safe='')}"
    escaped = sp_login.replace("&", "&amp;")

    def entry(method, url, status, *, location=None, body="", post=None, cookie=None, sends=None):
        headers = [{"name": "Location", "value": location}] if location else []
        if cookie:
            headers.append({"name": "Set-Cookie", "value": cookie})
        request = {"method": method, "url": url, "httpVersion": "HTTP/1.1", "headers": [],
                   "cookies": [{"name": "MoodleSession", "value": sends}] if sends else [],
                   "queryString": _raw_query(url), "headersSize": -1, "bodySize": -1}
        if post:
            request["headers"] = [{"name": "Content-Type", "value": "application/x-www-form-urlencoded"}]
            request["postData"] = {"mimeType": "application/x-www-form-urlencoded",
                                   "text": "&".join(f"{k}={quote(v, safe='')}" for k, v in post),
                                   "params": [{"name": k, "value": v} for k, v in post]}
        return {"startedDateTime": "2026-11-18T10:00:00.000+01:00", "time": 5, "request": request,
                "response": {"status": status, "statusText": "", "httpVersion": "HTTP/1.1",
                             "headers": headers, "cookies": [],
                             "content": {"size": len(body), "mimeType": "text/html", "text": body},
                             "redirectURL": location or "", "headersSize": -1, "bodySize": -1},
                "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2}}

    form = (f'<form method="post" action="{base}/acs">'
            f'<input type="hidden" name="RelayState" value="{escaped}">'
            f'<input type="hidden" name="SAMLResponse" value="PD94bWwgdmVyc2lvbj0iMS4wIj8-stale"></form>')
    return json.dumps({"log": {"version": "1.2", "creator": {"name": "Firefox"}, "pages": [], "entries": [
        # Someone else's university first: the capture clicked the third link.
        entry("GET", f"{base}/login/index.php", 200,
              body=_idp_links(base, OTHER_IDPS) + f'<a class="btn" href="{escaped}">Log in with IP Paris</a>'),
        entry("GET", sp_login, 303, location=sso),
        entry("GET", sso, 200, body=form),
        entry("POST", f"{base}/acs", 303, location=f"{base}/my/",
              cookie="MoodleSession=stale-moodle-session; Path=/",
              post=[("RelayState", sp_login), ("SAMLResponse", "PD94bWwgdmVyc2lvbj0iMS4wIj8-stale")]),
        entry("GET", f"{base}/my/", 200, body="<html>my courses</html>", sends="stale-moodle-session"),
    ]}}).encode()


def test_a_url_value_is_swapped_only_where_it_is_needed():
    """Step 2 *is* a request to the RelayState URL; it never depended on it."""
    script = _script_for(_moodle_capture("https://m.test"), 4)
    step_two = next(line for line in script.splitlines() if line.startswith("URL_02="))
    # Its own query values may still be read live (the idp hash is), but the
    # URL is not replaced wholesale by the RelayState variable.
    assert "/auth/saml2/login.php?" in step_two, step_two
    assert "RELAYSTATE" not in step_two, step_two


def test_each_request_uses_the_value_from_its_own_source():
    """The ACS POST's RelayState comes from the IdP's form, not the login page."""
    script = _script_for(_moodle_capture("https://m.test"), 4)
    grabs = dict(re.findall(r'^(\w+)="\$\(grab "\$WORK/step(\d+)" RelayState ', script, re.M))
    post = next(line for line in script.splitlines() if '"RelayState=${' in line)
    variable = re.search(r"\$\{(\w+)\}", post).group(1)
    assert grabs.get(variable) == "03", (grabs, post)


@needs_bash
@pytest.mark.skipif(shutil.which("curl") is None, reason="needs curl")
def test_the_moodle_saml_flow_replays_to_the_courses_page(tmp_path):
    """End to end, against a stand-in that issues fresh SAML values every run."""
    import secrets
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, quote, urlsplit
    import html as html_module

    fresh = {"request": secrets.token_hex(8), "response": "PD94" + secrets.token_hex(16),
             "session": secrets.token_hex(16)}

    class Moodle(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body=b"", headers=()):
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            base = f"http://{self.headers['Host']}"
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            sp_login = f"{base}/auth/saml2/login.php?wants=x&idp={IDP_HASH}&passive=off"
            if url.path == "/login/index.php":
                # Live, the options come in another order, the chosen one between.
                link = html_module.escape(sp_login)
                return self.reply(200, (_idp_links(base, OTHER_IDPS[1:]) + f'<a href="{link}">Log in</a>'
                                        + _idp_links(base, OTHER_IDPS[:1])).encode())
            if url.path == "/auth/saml2/login.php" and query.get("idp") != [IDP_HASH]:
                # Another institution's own login page: a dead end for this account.
                return self.reply(200, b'<form><input name="j_username"></form>')
            if url.path == "/auth/saml2/login.php":
                sso = f"/idp/SSO?SAMLRequest={fresh['request']}&RelayState={quote(sp_login, safe='')}"
                return self.reply(303, headers=[("Location", sso)])
            if url.path == "/idp/SSO" and query.get("SAMLRequest", [""])[0] == fresh["request"]:
                relay = html_module.escape(query["RelayState"][0])
                form = (f'<form action="{base}/acs"><input name="RelayState" value="{relay}">'
                        f'<input name="SAMLResponse" value="{fresh["response"]}"></form>')
                return self.reply(200, form.encode())
            if url.path == "/my/" and f"MoodleSession={fresh['session']}" in (self.headers.get("Cookie") or ""):
                return self.reply(200, b"<html>my courses</html>")
            return self.reply(400)

        def do_POST(self):
            base = f"http://{self.headers['Host']}"
            form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            expected = f"{base}/auth/saml2/login.php?wants=x&idp={IDP_HASH}&passive=off"
            if form.get("RelayState", [""])[0] != expected or form.get("SAMLResponse", [""])[0] != fresh["response"]:
                return self.reply(400)
            return self.reply(303, headers=[("Location", f"{base}/my/"),
                                            ("Set-Cookie", f"MoodleSession={fresh['session']}; Path=/")])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Moodle)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        path = tmp_path / "chain.sh"
        path.write_text(_script_for(_moodle_capture(base), 4))
        done = subprocess.run([BASH, str(path)], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "TMPDIR": str(tmp_path)})
    finally:
        server.shutdown()
        server.server_close()

    assert "blank argument" not in done.stderr, done.stderr
    assert re.search(r"step \d+: HTTP 200 GET /my/", done.stdout), done.stdout + done.stderr


@needs_bash
@pytest.mark.skipif(shutil.which("curl") is None, reason="needs curl")
def test_an_empty_url_skips_the_step_with_a_plain_message(tmp_path):
    """No redirect where the capture had one: say which step and why, not curl's
    "option : blank argument where content is expected"."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class NoRedirect(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), NoRedirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        path = tmp_path / "chain.sh"
        path.write_text(_script_for(_session_capture(base), 1))
        done = subprocess.run([BASH, str(path)], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "TMPDIR": str(tmp_path)})
    finally:
        server.shutdown()
        server.server_close()

    assert "blank argument" not in done.stderr
    assert "step 02: skipped -- its URL came out empty" in done.stderr, done.stderr
    # Said once: no "HTTP 000 <-- the capture had ..." and no "did not redirect"
    # for a response that never existed.
    assert "step 02: HTTP" not in done.stderr
    assert done.stderr.count("did not redirect") == 1, done.stderr


def test_the_option_chosen_among_several_is_picked_not_the_first():
    """A login page lists ten institutions; the capture chose one of them.

    Reading the first `idp=` link sent people to somebody else's university.
    """
    script = _script_for(_moodle_capture("https://m.test"), 4)
    assert re.search(rf'^IDP="\$\(pick "\$WORK/step01" idp {IDP_HASH} RT_IDP\)"', script, re.M), script
    for other in OTHER_IDPS:
        assert other not in script


def test_a_session_named_value_never_falls_back_to_the_captured_one():
    """Moodle's sesskey is word-shaped enough to pass for a fixed name."""
    key = "WQ4IGGANvC"

    def entry(method, url, body=""):
        return {"startedDateTime": "2026-11-18T10:00:00.000+01:00", "time": 5,
                "request": {"method": method, "url": url, "httpVersion": "HTTP/1.1",
                            "headers": [], "cookies": [], "queryString": _raw_query(url),
                            "headersSize": -1, "bodySize": -1},
                "response": {"status": 200, "statusText": "", "httpVersion": "HTTP/1.1",
                             "headers": [], "cookies": [],
                             "content": {"size": len(body), "mimeType": "text/html", "text": body},
                             "redirectURL": "", "headersSize": -1, "bodySize": -1},
                "cache": {}, "timings": {"send": 0, "wait": 3, "receive": 2}}

    capture = json.dumps({"log": {"version": "1.2", "creator": {"name": "Firefox"}, "pages": [],
                                  "entries": [
        entry("GET", "https://m.test/my/", f'<script>M.cfg = {{"sesskey":"{key}"}};</script>'),
        entry("POST", f"https://m.test/lib/ajax/service.php?sesskey={key}&info=x"),
    ]}}).encode()
    script = _script_for(capture, 1)
    assert re.search(r'grab "\$WORK/step01" sesskey', script), script
    assert key not in script
    assert replay._is_fixed_value(key)   # why the name has to decide
    assert replay._SESSION_NAME.search("sesskey")
    assert not replay._SESSION_NAME.search("auth")   # a fixed provider name, kept


def test_only_a_real_choice_is_carried_into_the_script():
    """One value is just the value; a token per link is still a token."""
    from app.replay import _offered

    assert _offered('<a href="/x?idp=aaa">', "idp") == set()
    assert _offered('<a href="/x?idp=aaa"><a href="/y?idp=aaa">', "idp") == set()
    assert _offered('<a href="/x?idp=aaa"><a href="/y?idp=bbb">', "idp") == {"aaa", "bbb"}
    assert _offered('<input type="radio" name="lang" value="fr"><input type="radio" name="lang" value="en">',
                    "lang") == {"fr", "en"}
    from app.replay import _SESSION_NAME
    for name in ("ticket", "csrf_token", "sesskey", "SAMLRequest", "execution", "state"):
        assert _SESSION_NAME.search(name), name
    assert not _SESSION_NAME.search("idp")


@needs_bash
def test_pick_sends_the_chosen_option_only_while_it_is_offered(load, tmp_path):
    links = '<a href="/l?idp=aaa">A</a><a href="/l?a=1&amp;idp=bbb">B</a>'

    def pick(chosen, env=None):
        (tmp_path / "r.headers").write_text("")
        (tmp_path / "r.body").write_text(links)
        harness = tmp_path / "run.sh"
        harness.write_text(f"set -uo pipefail\n{grab_helper(load)}\n"
                           f'pick "{tmp_path}/r" idp {chosen} RT_IDP\n')
        done = subprocess.run([BASH, str(harness)], capture_output=True, text=True,
                              env={**os.environ, **(env or {})})
        assert done.returncode == 0, done.stderr
        return done.stdout, done.stderr

    assert pick("bbb") == ("bbb", "")
    value, notes = pick("zzz")
    assert value == ""
    assert "offers 2 values for idp" in notes and "aaa" in notes and "RT_IDP=..." in notes
    assert pick("zzz", {"RT_IDP": "aaa"})[0] == "aaa"


@needs_bash
def test_grab_unescapes_what_each_shape_escapes(load, tmp_path):
    """The value itself, whatever the page wrapped it in."""
    value, _ = grab(load, tmp_path, "RelayState", "''",
                    body='<input type="hidden" name="RelayState" '
                         'value="https://m.test/login.php?a=1&amp;b=2&amp;c=&quot;3&quot;">')
    assert value == 'https://m.test/login.php?a=1&b=2&c="3"'
    # How Moodle's IdP writes it: lowercase hex, every separator escaped.
    value, _ = grab(load, tmp_path, "RelayState", "''",
                    body='<input type="hidden" name="RelayState" value="https&#x3a;&#x2f;&#x2f;'
                         'm.test&#x2f;auth&#x2f;login.php&#x3f;wants&amp;idp&#x3d;ab12&amp;x&#61;1">')
    assert value == "https://m.test/auth/login.php?wants&idp=ab12&x=1"
    # Decoded once: an escaped ampersand stays an ampersand followed by text.
    value, _ = grab(load, tmp_path, "v", "''", body='<input name="v" value="a&amp;#x3a;b">')
    assert value == "a&#x3a;b"
    value, _ = grab(load, tmp_path, "back", "''",
                    body='{"back": "https:\\/\\/m.test\\/x"}')
    assert value == "https://m.test/x"
