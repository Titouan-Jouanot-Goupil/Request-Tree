"""The three stages every capture case is expanded into.

The split is not arbitrary -- it is a split by *who to blame*:

1. **analyse** and 2. **generate** run entirely against a stored capture. They
   are offline, deterministic, and repeatable, so a failure in either is a
   regression in this project. Blame: code.
3. **replay** talks to the live site. A failure here may be a regression, but it
   is far more often the site having moved on, or this machine having no network
   or no credentials. Blame: upstream or environment.

Keeping that distinction visible in the output is most of the value of this
suite. "ancestors 10, expected 28" and "the university redesigned its login
page" look identical in a plain pass/fail, and they call for opposite responses.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import secrets
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from app import har
from app.graph import CREDENTIAL_PARAM, IDENTITY_PARAM

from . import prompt
from .case import CaptureCase
from .report import FAIL, PASS, SKIP, WARN

#: `responses: /tmp/request-tree-xxxx (deleted when this script exits)`
_WORKSPACE = re.compile(r"^responses: (\S+)", re.M)
_STEP = re.compile(r"^step (\d+): HTTP (\S+)", re.M)
_DIVERGED = re.compile(r"^step (\d+): HTTP (\S+).*<-- the capture had (\S+)", re.M)
#: A value the capture had that the live response does not carry anywhere a
#: pattern could read it: the flows differ, or the page builds it in script.
_ABSENT = re.compile(r"^note: (\S+) is not in the response", re.M)
#: A value that is there, named, and still unreadable -- a gap in this project's
#: extractor rather than a change upstream, so this one is ours to fix.
_UNPARSEABLE = re.compile(r"^warning: (\S+) is named in", re.M)
_CURL_FAILED = re.compile(r"^step (\d+): (curl exited \d+ .*)$", re.M)
#: The script's own declaration of what it must be given, one `need` per value.
#: Read from there rather than from the substitution sites: those differ in form
#: between a credential and a minted identifier, and this is the single list the
#: script itself acts on.
_REQUIRED_VAR = re.compile(r"^need (RT_[A-Z0-9_]+)", re.M)
#: The same lines with their explanation -- shell-quoted, possibly over several
#: lines -- which is what the operator is shown before being asked.
_NEED_LINE = re.compile(r"""^need (RT_[A-Z0-9_]+) ((?:'[^']*'|"(?:[^"\\]|\\.)*"|[^\s'"])+)""", re.M)


def _sign_in_hosts(explanation: str) -> frozenset[str]:
    """The hosts of the sign-in pages an explanation names."""
    return frozenset(re.findall(r"https?://([^/\s]+)/", explanation))


def _is_account(variable: str) -> bool:
    """An account name or its password -- the only values reused across cases."""
    field = prompt.describe(variable)
    return bool(CREDENTIAL_PARAM.search(field) or IDENTITY_PARAM.search(field))


def need_explanations(script: str) -> dict[str, str]:
    """``RT_X -> what goes in it``, as the script itself explains it."""
    explained: dict[str, str] = {}
    for variable, quoted in _NEED_LINE.findall(script):
        try:
            explained[variable] = " ".join(shlex.split(quoted))
        except ValueError:
            continue
    return explained
#: What the script prints for each input it needs and was not given.
_MISSING_INPUT = re.compile(r"^missing: (RT_[A-Z0-9_]+)", re.M)
#: `${RT_X:-captured}` -- the script carrying a value it should be given. There
#: should never be one of these; the check below is what keeps it that way. An
#: empty default, `${RT_X:-}`, carries nothing and is how optional values read.
_OPTIONAL_VAR = re.compile(r"\$\{(RT_[A-Z0-9_]+):-[^}]")


# ---------------------------------------------------------------- helpers


def _generate(spec: str) -> str:
    """A fresh value for a case-declared input."""
    if spec == "random-hex":
        return secrets.token_hex(32)
    if spec == "random-uuid":
        return str(uuid.uuid4())
    raise ValueError(
        f"unknown input spec {spec!r}; expected 'random-hex' or 'random-uuid'"
    )


def register_capture_secrets(context, path: Path) -> int:
    """Teach the redactor the credentials inside the capture itself.

    Browsers do not reliably scrub the login form on export, so a capture
    routinely carries the password that was typed into it. That value must never
    reach the transcript, and it is not one the user typed this time, so nothing
    else would catch it.
    """
    entries, _ = har.parse(path.read_bytes())
    found = 0
    for entry in entries:
        for param in entry.postParams:
            name = param.get("name") or ""
            value = (param.get("value") or "").strip()
            if not value or len(value) < 3:
                continue
            if CREDENTIAL_PARAM.search(name):
                context.redact.literal(value, "captured-pw")
                found += 1
            elif IDENTITY_PARAM.search(name):
                context.redact.literal(value, "captured-user")
                found += 1
    context.state["capture_entries"] = len(entries)
    return found


def _read_body(prefix: Path) -> str:
    """A saved response body, decoded the way its server said to.

    Not every site is UTF-8: the grades page is ISO-8859-1, and read as UTF-8
    its own title -- "Mon dossier pédagogique" -- no longer matches itself.
    """
    raw = prefix.with_suffix(".body").read_bytes()
    headers = prefix.with_suffix(".headers")
    charset = None
    if headers.exists():
        # The last Content-Type wins: curl writes every hop's headers.
        found = re.findall(r"(?im)^content-type:.*?charset=[\"']?([\w.:-]+)",
                           headers.read_text(errors="replace"))
        charset = found[-1] if found else None
    for encoding in (charset, "utf-8"):
        if not encoding:
            continue
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def resolve_target(entries: list[dict], target) -> int:
    """Index of the request a case points at, by exact path (minus any
    `;jsessionid=`), narrowed by method, status and query text when given."""
    hits = [
        row["id"]
        for row in entries
        if (row.get("path") or "").split(";", 1)[0] == target.path
        and (target.method is None or row.get("method") == target.method)
        and (target.status is None or row.get("status") == target.status)
        and (target.query is None or target.query in (row.get("url") or "").partition("?")[2])
    ]
    if not hits:
        near = sorted({row.get("path", "") for row in entries if target.path in (row.get("url") or "")})
        raise LookupError(
            f"no request with path {target.path!r} in this capture"
            + (f"; the path appears inside the URL of: {', '.join(near[:4])}" if near else "")
        )
    return hits[-1] if target.pick == "last" else hits[0]


# ------------------------------------------------------------- the stages


def analyse(context, case: CaptureCase) -> None:
    """Upload the capture and check the tree that comes back. Blame: code."""
    report, client = context.report, context.client
    path = context.capture_path(case)
    if not path.is_file():
        # Not a failure. Captures are never committed -- they hold live
        # credentials -- so an absent one means "not on this machine", and the
        # suite has to stay usable without it.
        raise context.Skip(
            f"{case.capture} is not in {context.capture_dir}. Put the capture "
            f"there (see captures/README.md) to run this case."
        )

    secrets = register_capture_secrets(context, path)
    report.check(
        PASS,
        "capture read and its own credentials registered for redaction",
        f"{secrets} credential field(s)",
    )

    answer = client.upload(path, timeout=context.timeout)
    meta = answer.json()
    context.state["session"] = meta["id"]
    report.check(PASS, f"POST /api/sessions -> {answer.status}", f"{answer.seconds:.2f}s")
    report.field("sourceSha", meta.get("sourceSha"))
    report.field(
        "entryCount",
        meta.get("entryCount"),
        f">= {case.capture_expect.min_entries}" if case.capture_expect.min_entries else None,
    )
    report.field("creator", f"{meta.get('creator')} {meta.get('creatorVersion')}", case.capture_expect.creator)
    signals = meta.get("signals") or {}
    report.field(
        "signals",
        f"bodies={signals.get('responseBodies')} referer={signals.get('withReferer')} "
        f"setCookies={signals.get('setCookies')} initiator={signals.get('withInitiator')}",
    )
    for seed in (meta.get("seeds") or [])[:4]:
        report.note(f"seed  #{seed.get('index')}  {seed.get('label')}")

    expect = case.capture_expect
    if expect.min_entries is not None:
        context.expect(
            (meta.get("entryCount") or 0) >= expect.min_entries,
            f"the capture holds at least {expect.min_entries} requests",
            f"only {meta.get('entryCount')} -- too thin to contain this workflow",
        )
    if expect.creator:
        context.expect(
            expect.creator.lower() in (meta.get("creator") or "").lower(),
            f"exported by {expect.creator}",
            f"creator is {meta.get('creator')!r}",
        )

    detail = client.session(meta["id"]).json()
    target = resolve_target(detail["entries"], case.target)
    context.state["target"] = target
    row = next(entry for entry in detail["entries"] if entry["id"] == target)
    report.check(PASS, f"target resolved by path == {case.target.path}", f"#{target}")
    report.field("url", row["url"])
    # Scheme, host and path: enough to say what the run is for. A query string
    # or a `;jsessionid=` may hold a ticket, so neither goes to the terminal.
    context.state["target_url"] = re.split(r"[?;#]", row["url"], maxsplit=1)[0]
    report.field("status", f"{row['method']} {row['status']} {row.get('mimeType')}")

    view = client.graph(meta["id"], target).json()
    context.state["view"] = view
    stats = view["stats"]
    report.check(PASS, f"GET /graph?target={target} -> 200", f"{len(view['nodes'])} nodes drawn")

    tree = case.tree
    report.field("rootLabel", view["rootLabel"], tree.root_label)
    report.field("startsAtLogin", view["startsAtLogin"], tree.starts_at_login)
    for name, floor in (
        ("spineLength", tree.spine_length_at_least),
        ("required", tree.required_at_least),
        ("ancestors", tree.ancestors_at_least),
    ):
        report.field(name, stats[name], f">= {floor}" if floor is not None else None)

    if tree.root_label is not None:
        context.expect(
            view["rootLabel"] == tree.root_label,
            f"the chain is rooted at {tree.root_label!r}",
            f"rooted at {view['rootLabel']!r} -- the walk did not reach the login",
        )
    if tree.starts_at_login is not None:
        context.expect(
            view["startsAtLogin"] == tree.starts_at_login,
            "the chain starts at the sign-in",
            f"startsAtLogin is {view['startsAtLogin']}",
        )
    for name, floor in (
        ("spineLength", tree.spine_length_at_least),
        ("required", tree.required_at_least),
        ("ancestors", tree.ancestors_at_least),
    ):
        if floor is None:
            continue
        context.expect(
            stats[name] >= floor,
            f"{name} is at least {floor}",
            f"{name} is {stats[name]} -- the chain collapsed; this workflow cannot "
            f"be explained by fewer than {floor}",
        )

    report.note()
    report.note(f"the chain, {len(view['steps'])} hops from the sign-in to the target:")
    for step in view["steps"]:
        kinds = ",".join(sorted({reason["kind"] for reason in step["reasons"]})) or "-"
        where = f"{step['host']}{step['path']}"
        report.note(
            f"  {step['position'] + 1:>2}. #{step['id']:<4} {step['method']:<5} "
            f"{step['status']:<3} {where[:58]:<58} {step['role']:<15} {kinds}"
        )

    reasons = [
        (reason["kind"], reason["why"])
        for step in view["steps"]
        for reason in step["reasons"]
    ]
    for kind, needle in tree.edges:
        hit = any(kind == edge_kind and needle in why for edge_kind, why in reasons)
        context.expect(
            hit,
            f"the {kind} edge carrying {needle} is in the chain",
            f"no {kind} reason mentions {needle} -- that dependency was lost",
        )


def generate(context, case: CaptureCase) -> None:
    """Fetch the replay script and check it before running it. Blame: code."""
    report, client = context.report, context.client
    session, target = context.state["session"], context.state["target"]

    answer = client.script(session, target)
    script = answer.text
    context.state["script"] = script
    steps = script.count("\ncurl \\")
    grabs = len(re.findall(r'^\w+="\$\(grab ', script, re.M))
    # A `need` line per value the script must be given. Nothing should ever be
    # `${RT_X:-...}`, which would mean the script carries the value itself.
    variables = sorted(set(_REQUIRED_VAR.findall(script)))
    defaulted = sorted(set(_OPTIONAL_VAR.findall(script)))
    context.state["credential_vars"] = variables

    report.check(PASS, f"GET /path.sh?target={target} -> 200", f"{len(script)} bytes")
    report.field("curl steps", steps, context.state["view"]["stats"]["required"])
    report.field("dynamic extractions", grabs)
    report.field("values to supply", " ".join(variables) or "none")

    context.expect(
        steps == context.state["view"]["stats"]["required"],
        "the script runs the chain and every request it depends on",
        f"{steps} curl steps for a required set of "
        f"{context.state['view']['stats']['required']}",
    )
    # Only where the graph found something a response produced. A workflow whose
    # only dependency is a value the page minted itself, or one with no tokens at
    # all, has nothing to re-extract -- demanding an extraction there fails a
    # perfectly good capture.
    required = set(context.state["view"]["requiredSet"])
    traceable = [
        edge
        for edge in context.state["view"]["edges"]
        if edge["kind"] == "token" and edge["from"] in required and edge["to"] in required
    ]
    report.field("token edges to re-extract", len(traceable))
    if traceable:
        context.expect(
            grabs > 0,
            "values are re-extracted from live responses rather than replayed stale",
            f"the graph traced {len(traceable)} value(s) to an earlier response, but the "
            f"script has no `grab` call: every one would be replayed stale",
        )
    else:
        report.check(
            PASS,
            "nothing in this chain was produced by a response, so nothing is re-extracted",
            "values the page minted itself are set once instead",
        )

    # Every value the script needs from outside must fail closed. A default
    # turns the file into a credential: a password obviously, but equally an
    # identifier the page minted, since those are usually bearer values that
    # open a record on their own.
    context.expect(
        not defaulted,
        "no value the script needs is carried inside it",
        f"{', '.join(defaulted)} has a default, so the script ships the captured "
        f"value and runs without being given one",
    )

    # The script is a file the user may share. Nothing secret may be in it --
    # not the password from the capture, and not the one typed this run.
    leaks = context.redact.audit(script)
    context.expect(
        not leaks,
        "no credential from the capture survives in the script",
        f"found {', '.join(leaks)} in the generated script",
    )

    bash = shutil.which("bash")
    if not bash:
        report.check(SKIP, "bash -n", "no bash on this machine")
        return
    workspace = Path(tempfile.mkdtemp(prefix="btests-"))
    try:
        path = workspace / "chain.sh"
        path.write_text(script)
        path.chmod(0o600)
        checked = subprocess.run([bash, "-n", str(path)], capture_output=True, text=True)
        context.expect(
            checked.returncode == 0,
            "the generated script is syntactically valid bash",
            f"bash -n exited {checked.returncode}: {checked.stderr.strip()[:300]}",
        )
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def replay(context, case: CaptureCase) -> None:
    """Run the script against the live site. Blame: upstream or environment."""
    report = context.report
    script = context.state["script"]
    variables = context.state["credential_vars"]

    bash, curl = shutil.which("bash"), shutil.which("curl")
    if not (bash and curl):
        raise context.Skip(
            f"needs bash and curl to run a replay; missing "
            f"{'bash ' if not bash else ''}{'curl' if not curl else ''}".strip()
        )

    # Inputs the case can satisfy itself -- a freshly generated identifier --
    # need no operator. Everything else is asked for.
    generated = {
        variable: _generate(spec)
        for variable, spec in case.replay.inputs
        if variable in variables
    }
    for variable in generated:
        report.check(
            PASS,
            f"{variable} generated fresh for this run",
            "the script refuses to carry one, and a reused identifier would stay "
            "valid after the run",
        )
    explanations = need_explanations(script)
    wanted = [v for v in variables if v not in generated]
    # The same account signing in at the same place is asked for once a run.
    # Only an account and its password, and only where this case signs in at a
    # host it was typed for: a password is never sent somewhere it was not meant
    # for just because two forms both call the field "password".
    reused: dict[str, str] = {}
    for variable in wanted:
        hosts = _sign_in_hosts(explanations.get(variable, ""))
        known = context.answers.get(variable)
        if known and _is_account(variable) and hosts & known[1]:
            reused[variable] = known[0]
    if reused:
        shared = sorted({host for v in reused for host in context.answers[v][1]
                         if host in _sign_in_hosts(explanations.get(v, ""))})
        report.check(
            PASS,
            f"{', '.join(sorted(reused))} reused from earlier in this run",
            f"same sign-in at {', '.join(shared)}; not asked again",
        )
    try:
        credentials = prompt.collect(
            [v for v in wanted if v not in reused],
            allow_prompt=context.allow_prompt,
            explanations=explanations,
            purpose=context.state.get("target_url"),
        )
    except prompt.NoCredentials as error:
        raise context.Skip(str(error)) from None
    for variable, value in credentials.items():
        hosts = _sign_in_hosts(explanations.get(variable, ""))
        if _is_account(variable) and hosts:
            context.answers[variable] = (value, hosts)
    credentials.update(reused)
    credentials.update(generated)
    for value in credentials.values():
        context.redact.literal(value, "supplied")
    report.check(
        PASS,
        "values collected for this run only",
        f"{len(credentials)} value(s), held in memory and passed by environment",
    )

    # Everything the script writes -- the cookie jar, every saved response --
    # lands under this directory, and the container mounts /tmp as a tmpfs, so
    # none of it touches a disk.
    workspace = Path(tempfile.mkdtemp(prefix="btests-"))
    path = workspace / "chain.sh"
    path.write_text(script)
    path.chmod(0o700)
    saved: str | None = None
    try:
        environment = {
            **os.environ,
            **credentials,
            # Needed to read the final response; deleted below, whatever happens.
            "KEEP_RESPONSES": "1",
            "TMPDIR": str(workspace),
        }
        try:
            run = subprocess.run(
                [bash, str(path)],
                capture_output=True,
                text=True,
                timeout=context.timeout,
                env=environment,
            )
        except subprocess.TimeoutExpired:
            raise context.Fail(
                f"the replay did not finish within {context.timeout:.0f}s "
                f"(RT_TIMEOUT); the site may be unreachable from this container",
                blame="environment",
            ) from None
        finally:
            credentials.clear()

        report.check(PASS, "the script ran to completion", f"exit {run.returncode}")
        report.block("stdout", run.stdout)
        if run.stderr.strip():
            report.block("stderr", run.stderr)

        statuses = dict(_STEP.findall(run.stdout + run.stderr))
        expected_steps = context.state["view"]["stats"]["required"]
        report.field("steps reported", f"{len(statuses)}", expected_steps)

        # A run that made no request at all says nothing about the live site, so
        # it must not be blamed on it. Either an input was missing -- the script
        # says so and that is this machine's business -- or the script aborted
        # for a reason of its own, which is ours. The symptom is identical from
        # the outside: a silent run and a report that no step happened.
        if not statuses:
            missing = _MISSING_INPUT.findall(run.stderr)
            if missing:
                raise context.Skip(
                    "the script refused to start without " + ", ".join(sorted(set(missing)))
                )
            raise context.Fail(
                "the script made no request at all. It did not stop for a missing "
                "input, so it aborted on its own -- the first line of its stderr "
                "is where to look",
                blame="code",
            )

        context.expect(
            len(statuses) == expected_steps,
            "every step of the chain ran",
            f"{len(statuses)} of {expected_steps} steps reported a status",
            blame="upstream",
        )

        diverged = _DIVERGED.findall(run.stderr)
        for number, got, wanted in diverged:
            report.check(
                FAIL, f"step {number} diverged", f"HTTP {got}, the capture had {wanted}"
            )
        context.expect(
            not diverged,
            "no step answered differently from the capture",
            f"{len(diverged)} step(s) diverged: "
            + ", ".join(f"#{n} got {g} wanted {w}" for n, g, w in diverged[:6]),
            blame="upstream",
        )

        absent = _ABSENT.findall(run.stderr)
        explained = dict(case.replay.known_notes)
        unexplained = [name for name in absent if name not in explained]
        for name in absent:
            report.check(
                WARN if case.replay.tolerate_absent_fields else FAIL,
                f"{name} is not in the live response",
                explained.get(name, "not expected for this case -- worth a look"),
            )
        if unexplained:
            report.note(
                f"{len(unexplained)} of these are new to this case: "
                f"{', '.join(unexplained)}. Once you know why, record it in the "
                f"case's known_notes so the next reader does not have to find out."
            )
        if absent and not case.replay.tolerate_absent_fields:
            context.expect(
                False,
                "every value the capture carried is in the live responses too",
                f"the live flow no longer produces {', '.join(absent[:6])}",
                blame="upstream",
                counted=False,
            )
        unparseable = _UNPARSEABLE.findall(run.stderr)
        for name in unparseable:
            report.check(FAIL, f"{name} is present but `grab` could not parse it")
        context.expect(
            not unparseable,
            "every value present in a response could be parsed out of it",
            f"`grab` has no pattern for {', '.join(unparseable[:6])}",
            blame="code",
        )
        # The script already establishes whether the response arrived, so repeat
        # its verdict rather than guessing at one here.
        for number, verdict in _CURL_FAILED.findall(run.stderr):
            arrived = "the response arrived" in verdict
            report.check(
                WARN if arrived else FAIL,
                f"step {number}: {verdict}",
                "" if arrived else "the step did not complete",
            )
            if not arrived:
                context.expect(
                    False,
                    f"step {number} completed",
                    verdict,
                    blame="upstream",
                    counted=False,
                )

        match = _WORKSPACE.search(run.stdout)
        if not match:
            raise context.Fail(
                "the script did not report where it saved its responses, so the "
                "final page cannot be read",
                blame="harness",
            )
        saved = match.group(1)
        final = Path(saved) / f"step{expected_steps:02d}"
        code = (final.with_suffix(".code").read_text().strip() if final.with_suffix(".code").exists() else "")
        body = _read_body(final) if final.with_suffix(".body").exists() else ""

        report.note()
        report.check(
            PASS if code == str(case.replay.status) else FAIL,
            f"the final step returned HTTP {code or '???'}",
            f"expected {case.replay.status}",
        )
        context.expect(
            code == str(case.replay.status),
            f"the target request answered {case.replay.status}",
            f"it answered {code or 'nothing'}",
            blame="upstream",
        )
        report.field("final response", f"{len(body)} bytes  step{expected_steps:02d}.body")

        report.note()
        report.note("the page it returned:")
        for check in case.replay.shape:
            outcome = check.run(body)
            report.check(
                PASS if outcome.ok else (WARN if outcome.advisory else FAIL),
                outcome.label,
                outcome.detail,
            )
            if not outcome.advisory:
                context.expect(
                    outcome.ok,
                    f"the page has {outcome.label}",
                    outcome.detail,
                    blame="upstream",
                    counted=False,
                )
        for check in case.replay.anti_shape:
            outcome = check.run(body)
            report.check(PASS if outcome.ok else FAIL, outcome.label, outcome.detail)
            context.expect(
                outcome.ok,
                f"the page is not {outcome.label}",
                outcome.detail,
                blame="upstream",
                counted=False,
            )
    finally:
        # The jar, the bodies and the script all hold live secrets.
        if saved:
            shutil.rmtree(saved, ignore_errors=True)
        shutil.rmtree(workspace, ignore_errors=True)
        leftovers = sorted(Path(tempfile.gettempdir()).glob("request-tree-*"))
        report.check(
            PASS if not leftovers else WARN,
            "the replay left nothing behind",
            f"{len(leftovers)} workspace(s) still in {tempfile.gettempdir()}"
            if leftovers
            else "workspace and script deleted",
        )
