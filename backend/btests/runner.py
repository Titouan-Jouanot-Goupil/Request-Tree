"""Discovery, execution and the verdict.

Cases are modules in ``cases/``, run in filename order. A module contributes
either a ``CASE`` (a declarative capture case, expanded into the three stages in
`stages.py`) or a ``run(context)`` function for a check that needs no capture.
One directory, two shapes, so the suite can grow in either direction without a
new mechanism.
"""
from __future__ import annotations

import importlib
import os
import pkgutil
import time
import traceback
from pathlib import Path

from . import stages
from .case import CaptureCase
from .client import ApiError, Client
from .redact import redactor_from_env
from .report import FAIL, PASS, SKIP, WARN, Report

#: Exit codes, chosen so a caller can act on them without reading the output.
OK = 0
CODE_FAILURE = 1  # a regression in this project
EXTERNAL_FAILURE = 2  # the live site, or this machine
HARNESS_FAILURE = 3  # the suite itself, redaction included


class Skip(Exception):
    """Not applicable here -- no capture, no credentials, no network."""


class Fail(Exception):
    def __init__(self, message: str, blame: str = "code"):
        super().__init__(message)
        self.blame = blame


class Context:
    Skip = Skip
    Fail = Fail

    def __init__(self, client: Client, report: Report, redact, settings: dict):
        self.client = client
        self.report = report
        self.redact = redact
        self.settings = settings
        self.capture_dir = Path(settings["capture_dir"])
        self.timeout = float(settings["timeout"])
        self.allow_prompt = settings["allow_prompt"]
        self.state: dict = {}
        #: Credentials typed earlier in this run, with the sign-in hosts they were
        #: typed for, so the next case signing in at the same place does not ask
        #: again. Memory only, like everything prompted: gone when the run ends.
        self.answers: dict[str, tuple[str, frozenset[str]]] = {}
        #: Failures in the stage currently running: (label, detail, blame).
        self.failures: list[tuple[str, str, str]] = []

    def capture_path(self, case: CaptureCase) -> Path:
        return self.capture_dir / case.capture

    def expect(
        self,
        ok: bool,
        label: str,
        detail: str = "",
        blame: str = "code",
        counted: bool = True,
    ) -> bool:
        """Record a check and carry on.

        A stage reports every problem it finds rather than stopping at the first.
        When the chain has collapsed, "spineLength 2, required 2, ancestors 2" is
        a diagnosis; the first of those three alone is a puzzle.
        """
        if counted:
            self.report.check(PASS if ok else FAIL, label, "" if ok else detail)
        if not ok:
            self.failures.append((label, detail, blame))
        return ok


class Stage:
    def __init__(self, number: str, title: str, action, blame: str):
        self.number, self.title, self.action, self.blame = number, title, action, blame


def _stages_for(case: CaptureCase, index: int) -> list[Stage]:
    def bind(function):
        return lambda context: function(context, case)

    found = [
        Stage(f"{index}.1", f"{case.id}: the capture analyses into the expected tree",
              bind(stages.analyse), "code"),
        Stage(f"{index}.2", f"{case.id}: the replay script is generated and valid",
              bind(stages.generate), "code"),
    ]
    if case.replayable:
        found.append(
            Stage(f"{index}.3", f"{case.id}: the replay reaches the real page",
                  bind(stages.replay), "upstream")
        )
    return found


def discover(only: list[str] | None = None) -> list[Stage]:
    """Every stage to run, in order."""
    package = importlib.import_module(f"{__package__}.cases")
    found: list[Stage] = []
    index = 0
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        case = getattr(module, "CASE", None)
        index += 1
        if case is not None:
            if not case.enabled or (only and case.id not in only):
                continue
            found.extend(_stages_for(case, index))
        elif hasattr(module, "run"):
            identity = getattr(module, "ID", info.name)
            if only and identity not in only:
                continue
            found.append(
                Stage(f"{index}.1", getattr(module, "TITLE", info.name),
                      module.run, getattr(module, "BLAME", "code"))
            )
    return found


def catalogue() -> list[tuple[str, str, str]]:
    """(id, kind, title) for --list."""
    package = importlib.import_module(f"{__package__}.cases")
    rows = []
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        case = getattr(module, "CASE", None)
        if case is not None:
            rows.append(
                (case.id, "capture" + ("" if case.enabled else ", disabled"), case.title)
            )
        elif hasattr(module, "run"):
            rows.append(
                (getattr(module, "ID", info.name), "check", getattr(module, "TITLE", info.name))
            )
    return rows


def run(settings: dict) -> int:
    redact = redactor_from_env()
    report = Report(redact, colour=settings.get("colour"))
    client = Client(settings["base_url"], timeout=settings["timeout"])
    context = Context(client, report, redact, settings)

    report.banner(
        "request-tree -- tests metiers",
        [
            ("started", time.strftime("%Y-%m-%dT%H:%M:%S%z")),
            ("server", settings["base_url"]),
            ("captures", f"{settings['capture_dir']}  "
                         f"({len(list(Path(settings['capture_dir']).glob('*.har')))} present)"
             if Path(settings["capture_dir"]).is_dir() else
             f"{settings['capture_dir']}  (missing)"),
            ("timeout", f"{settings['timeout']:.0f}s per replay"),
            ("redaction", "on -- secrets shown as <kind:length:hash>, salted per run"
                          if redact.enabled else "OFF (RT_NO_REDACT) -- do not share this output"),
            ("credentials", "prompted when needed" if settings["allow_prompt"]
                            else "not prompted (--no-credentials)"),
        ],
    )

    try:
        health = client.wait_until_ready(settings["wait"]).json()
    except Exception as error:
        report.check(FAIL, "the server under test never answered", str(error))
        report.write("")
        report.write(" Nothing could be tested. Is the `app` service running?")
        return EXTERNAL_FAILURE
    report.write(f" server build {health.get('build')}  selfTestOk={health.get('selfTestOk')}")
    report.write("")

    # Only admins can use the app. compose.test.yml makes a throwaway one on the
    # test server's tmpfs; against any other server, set RT_ADMIN_USER/PASSWORD.
    try:
        client.login(settings["admin_user"], settings["admin_password"])
    except Exception as error:
        report.check(FAIL, "could not sign in to the server under test", str(error))
        report.write("")
        report.write(" Set RT_ADMIN_USER and RT_ADMIN_PASSWORD to an admin of that server")
        report.write(" (python -m app.admin_cli create <name> inside its container).")
        return EXTERNAL_FAILURE

    found = discover(settings.get("only"))
    if not found:
        report.check(FAIL, "no cases to run", f"--only {settings.get('only')}")
        return HARNESS_FAILURE

    rows: list[tuple[str, str, str, float, str]] = []
    blame: dict[str, int] = {}
    #: A case's later stages build on its earlier ones -- stage 2 needs the
    #: session stage 1 created -- so once one stops, the rest of that case does.
    stopped: dict[str, tuple[str, str]] = {}

    for stage in found:
        prefix = stage.number.split(".")[0]
        if prefix in stopped:
            outcome, reason = stopped[prefix]
            report.section(stage.number, stage.title)
            report.check(SKIP, f"not run: {reason}")
            report.close_section(SKIP, 0.0)
            rows.append((stage.number, stage.title, SKIP, 0.0, reason))
            continue

        report.section(stage.number, stage.title)
        context.failures = []
        started = time.monotonic()
        outcome, why = PASS, ""
        try:
            stage.action(context)
        except Skip as reason:
            outcome, why = SKIP, str(reason)
            report.check(SKIP, "skipped", str(reason))
            blame["environment"] = blame.get("environment", 0) + 1
            stopped[prefix] = (SKIP, f"this case was skipped: {reason}")
        except Fail as reason:
            outcome, why = FAIL, str(reason)
            report.check(FAIL, "stage failed", str(reason))
            context.failures.append((stage.title, str(reason), reason.blame))
        except ApiError as error:
            outcome, why = FAIL, str(error)
            report.check(FAIL, f"{error.method} {error.path} answered {error.status}", error.body[:300])
            context.failures.append((stage.title, str(error), stage.blame))
        except Exception as error:  # a bug in a case, or in the harness
            outcome, why = FAIL, f"{type(error).__name__}: {error}"
            report.check(FAIL, "the stage raised", why)
            report.block("traceback", traceback.format_exc(), limit=40)
            context.failures.append((stage.title, why, "harness"))

        if context.failures:
            outcome = FAIL
            why = why or context.failures[0][1]
            for _, _, who in context.failures:
                blame[who] = blame.get(who, 0) + 1
            stopped[prefix] = (FAIL, "an earlier stage of this case failed")

        seconds = time.monotonic() - started
        report.close_section(outcome, seconds)
        rows.append((stage.number, stage.title, outcome, seconds, why))

    # Whatever else happened, the transcript must not carry a secret.
    leaks = redact.audit(report.full_text())
    if leaks:
        report.check(FAIL, "REDACTION FAILED", f"{', '.join(leaks)} reached the transcript")
        blame["harness"] = blame.get("harness", 0) + 1

    session = context.state.get("session")
    if session and not settings.get("keep"):
        client.drop(session)
        remaining = len(client.get("/api/sessions").json())
        report.write(f" cleanup  session dropped; {remaining} session(s) left on the server")
        report.write("")

    report.summary(rows, blame)

    if leaks:
        return HARNESS_FAILURE
    if blame.get("harness"):
        return HARNESS_FAILURE
    if blame.get("code"):
        return CODE_FAILURE
    if blame.get("upstream") or any(row[2] is FAIL for row in rows):
        return EXTERNAL_FAILURE
    return OK


def settings_from_env(**overrides) -> dict:
    settings = {
        "base_url": os.environ.get("RT_BASE_URL", "http://127.0.0.1:8080"),
        "capture_dir": os.environ.get("RT_CAPTURE_DIR", "captures"),
        "timeout": float(os.environ.get("RT_TIMEOUT", "300")),
        "wait": float(os.environ.get("RT_WAIT", "60")),
        "admin_user": os.environ.get("RT_ADMIN_USER", ""),
        "admin_password": os.environ.get("RT_ADMIN_PASSWORD", ""),
        "allow_prompt": True,
        "colour": None,
        "only": None,
        "keep": False,
    }
    settings.update({k: v for k, v in overrides.items() if v is not None})
    return settings
