"""Is the image under test sane at all, and is it the image we think it is?

Runs first and deliberately cheaply. Every later case depends on the server
agreeing with itself about the capture it was given, and the server already
carries a self-check for exactly that -- a tiny capture embedded in the code,
analysed at startup, whose answers are known. If that fails there is no point
uploading 13 MB to find out.

It also prints the build fingerprint and the interpreter version. Those two
lines once took a long exchange of guesswork to establish by hand: two instances
disagreed about the same capture, and the cause was the Python version, which
nothing visible reported.
"""
from __future__ import annotations

from ..report import PASS

ID = "server"
TITLE = "the image under test is identifiable and self-consistent"
BLAME = "code"


def run(context) -> None:
    report, client = context.report, context.client

    health = client.health().json()
    report.check(PASS, "GET /api/health -> 200")
    report.field("build", health.get("build"))
    report.field("sessions", health.get("sessions"))
    report.field("selfTestOk", health.get("selfTestOk"), True)

    context.expect(
        health.get("status") == "ok",
        "the server reports itself healthy",
        f"status is {health.get('status')!r}",
    )
    context.expect(
        health.get("selfTestOk") is True,
        "the engine agrees with its own self-check",
        "failed checks: " + ", ".join(health.get("failedChecks") or ["?"]),
    )

    diagnostics = client.diagnostics().json()
    # A kernel version is long, mixed-case and full of digits, so the entropy
    # layer takes it for a token. It is the opposite of a secret: it is the line
    # that tells two disagreeing instances apart.
    context.redact.keep(diagnostics.get("platform") or "")
    context.redact.keep(health.get("build") or "")
    report.field("python", diagnostics.get("python"))
    report.field("platform", diagnostics.get("platform"))
    configuration = diagnostics.get("config") or {}
    report.field(
        "config",
        " ".join(f"{name}={value}" for name, value in sorted(configuration.items())),
    )

    checks = (diagnostics.get("selfTest") or {}).get("checks") or {}
    for name, ok in sorted(checks.items()):
        context.expect(ok, f"self-check {name}", "this check does not pass on this build")

    context.expect(
        bool(health.get("build")),
        "the build is fingerprinted",
        "no build id: two instances could not be told apart",
    )
