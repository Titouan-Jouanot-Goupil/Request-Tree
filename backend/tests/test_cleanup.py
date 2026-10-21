"""The generated script must not leave credentials in /tmp.

Every saved response holds live session cookies and freshly issued tokens, and
the cookie jar holds them outright. The script removes its own directory however
it ends, and sweeps away leftovers from runs that could not clean up after
themselves.
"""
import os
import shutil
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

from app import har, replay
from app.graph import DependencyGraph

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")
FIXTURES = Path(__file__).parent / "fixtures"


def script_for(name="saml.har"):
    raw = (FIXTURES / name).read_bytes()
    entries, _ = har.parse(raw)
    import json

    graph = DependencyGraph(entries, json.loads(raw)["log"]["entries"])
    target = next(i for i, e in enumerate(entries) if "Agenda.aspx" in e.url)
    spine, _ = graph.spine(target)
    steps = sorted(graph.required_set(spine))
    return replay.as_curl_script(graph, steps, target, chain=spine)


def run(tmp_path, script, env=None, signal=None):
    """Run a script with TMPDIR pointed somewhere we can inspect."""
    path = tmp_path / "chain.sh"
    path.write_text(script)
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir(exist_ok=True)
    environment = {**os.environ, "TMPDIR": str(tmpdir), **(env or {})}

    if signal is None:
        result = subprocess.run(
            [BASH, str(path)], capture_output=True, text=True, timeout=120,
            env=environment,
        )
        return result, tmpdir

    process = subprocess.Popen(
        [BASH, str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=environment,
    )
    time.sleep(0.6)          # let it create the directory and start working
    process.send_signal(signal)
    out, err = process.communicate(timeout=30)
    return subprocess.CompletedProcess(process.args, process.returncode, out, err), tmpdir


def leftovers(tmpdir):
    return sorted(p.name for p in tmpdir.glob("request-tree-*"))


def test_the_workspace_is_removed_when_the_script_finishes(tmp_path):
    """The hosts in the fixture do not resolve, so every step fails -- which is
    the point: cleanup must not depend on the replay succeeding."""
    _, tmpdir = run(tmp_path, script_for())
    assert leftovers(tmpdir) == []


def test_the_cookie_jar_lives_inside_the_workspace(tmp_path):
    script = script_for()
    assert 'JAR="$WORK/cookies"' in script, "one directory to remove, not two"
    _, tmpdir = run(tmp_path, script)
    assert list(tmpdir.iterdir()) == []


def test_interrupting_the_script_still_cleans_up(tmp_path):
    import signal as signals

    result, tmpdir = run(tmp_path, script_for(), signal=signals.SIGINT)
    assert leftovers(tmpdir) == [], result.stdout + result.stderr


def test_terminating_the_script_still_cleans_up(tmp_path):
    import signal as signals

    result, tmpdir = run(tmp_path, script_for(), signal=signals.SIGTERM)
    assert leftovers(tmpdir) == [], result.stdout + result.stderr


def test_keep_responses_opts_out_and_says_what_it_is_keeping(tmp_path):
    result, tmpdir = run(tmp_path, script_for(), env={"KEEP_RESPONSES": "1"})
    kept = leftovers(tmpdir)
    assert len(kept) == 1
    assert "live cookies and tokens" in result.stderr
    assert "(kept" in result.stdout


def test_a_force_killed_run_is_swept_away_by_the_next_one(tmp_path):
    """SIGKILL cannot be trapped, so the only way to recover is for a later run
    to notice the leftovers."""
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    stale = tmpdir / "request-tree-ABCD1234"
    stale.mkdir()
    (stale / "cookies").write_text("session=secret-value")
    # make it look like it was abandoned over an hour ago
    old = time.time() - 7200
    os.utime(stale, (old, old))

    _, tmpdir = run(tmp_path, script_for())
    assert not stale.exists(), "a stale workspace must be removed by the next run"


def test_a_recent_workspace_is_left_alone(tmp_path):
    """Otherwise one run would delete a concurrent run's responses."""
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    fresh = tmpdir / "request-tree-EFGH5678"
    fresh.mkdir()
    (fresh / "cookies").write_text("in use")

    run(tmp_path, script_for())
    assert fresh.exists(), "a workspace still in use must not be swept away"


def test_the_sweep_touches_nothing_else_in_tmp(tmp_path):
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    old = time.time() - 7200
    for name in ("tmp.SomeoneElse", "important-data", "request-tree.txt"):
        victim = tmpdir / name
        victim.mkdir()
        os.utime(victim, (old, old))

    run(tmp_path, script_for())
    assert sorted(p.name for p in tmpdir.iterdir()) == [
        "important-data", "request-tree.txt", "tmp.SomeoneElse",
    ]


def test_files_are_created_private_to_the_user(tmp_path):
    script = script_for()
    assert "umask 077" in script
    _, tmpdir = run(tmp_path, script, env={"KEEP_RESPONSES": "1"})
    work = next(tmpdir.glob("request-tree-*"))
    assert work.stat().st_mode & 0o077 == 0, "the workspace must not be group/world readable"
    for item in work.iterdir():
        assert item.stat().st_mode & 0o077 == 0, f"{item.name} is readable by others"


def test_the_epilogue_explains_how_to_keep_them(tmp_path):
    script = script_for()
    assert "KEEP_RESPONSES=1" in script
    assert "deleted on exit" in script
