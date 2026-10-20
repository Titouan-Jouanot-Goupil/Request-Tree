"""The curl export has to actually run, with live values rather than stale ones."""
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from app import replay
from app.graph import build_view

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
    assert "could not re-extract nope" in result.stderr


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
        for match in re.finditer(r"(?<!\\)\$(?!\{[A-Z0-9_]+\})", argument):
            pytest.fail(f"unescaped $ in {argument!r} at {match.start()}")


def test_steps_save_their_responses_for_extraction(load):
    script, _, spine, _ = script_for(load, "saml.har", "/portal/Agenda.aspx")
    for step in range(1, len(spine) + 1):
        assert f'-D "$WORK/step{step:02d}.headers"' in script
        assert f'-o "$WORK/step{step:02d}.body"' in script
