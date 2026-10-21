"""The transcript.

One run produces one document, meant to be read top to bottom by a person and
then pasted somewhere for review. So it is written for that: every HTTP call,
every assertion with both the value found and the value expected, and the
complete output of the replay -- all of it through the redactor.

The one rule here is that a failure must carry its context. An assertion that
prints only "expected 28, got 10" sends the reader back to guesswork; the point
of this suite is to end guesswork, so a failing check prints what it was looking
at as well.
"""
from __future__ import annotations

import os
import shutil
import sys
import time

from .redact import Redactor

PASS, FAIL, WARN, SKIP, INFO = "pass", "fail", "warn", "skip", "info"

_MARK = {PASS: "ok  ", FAIL: "FAIL", WARN: "warn", SKIP: "skip", INFO: "    "}

#: Terminals get colour, pipes and files do not -- a transcript pasted into a
#: chat should not arrive full of escape sequences.
_COLOUR = {PASS: "\033[32m", FAIL: "\033[31m", WARN: "\033[33m", SKIP: "\033[90m", INFO: ""}
_RESET = "\033[0m"


class Report:
    def __init__(self, redactor: Redactor, stream=None, colour: bool | None = None):
        self.redact = redactor
        self.stream = stream or sys.stdout
        self.width = min(shutil.get_terminal_size((96, 24)).columns, 100)
        if colour is None:
            colour = self.stream.isatty() and os.environ.get("NO_COLOR", "") == ""
        self.colour = colour
        #: Everything written, kept so the redaction audit can re-read it.
        self.transcript: list[str] = []
        self.counts = {PASS: 0, FAIL: 0, WARN: 0, SKIP: 0}

    # -- plumbing --------------------------------------------------------

    def write(self, line: str = "") -> None:
        clean = self.redact.text(line)
        self.transcript.append(clean)
        print(clean, file=self.stream, flush=True)

    def full_text(self) -> str:
        return "\n".join(self.transcript)

    # -- structure -------------------------------------------------------

    def banner(self, title: str, pairs: list[tuple[str, str]]) -> None:
        self.write("=" * self.width)
        self.write(f" {title}")
        self.write("=" * self.width)
        for name, value in pairs:
            self.write(f" {name:<14} {value}")
        self.write()

    def section(self, number: str, title: str) -> None:
        head = f"--- {number}  {title} "
        self.write(head + "-" * max(0, self.width - len(head)))

    def close_section(self, outcome: str, seconds: float) -> None:
        label = {PASS: "PASSED", FAIL: "FAILED", SKIP: "SKIPPED", WARN: "PASSED (warnings)"}[outcome]
        self.write(f"    {label} in {seconds:.2f}s")
        self.write()

    # -- the content -----------------------------------------------------

    def check(self, outcome: str, label: str, detail: str = "") -> None:
        if outcome in self.counts:
            self.counts[outcome] += 1
        mark = _MARK[outcome]
        if self.colour and _COLOUR[outcome]:
            mark = f"{_COLOUR[outcome]}{mark}{_RESET}"
        self.write(f"  [{mark}] {label}" + (f"   {detail}" if detail else ""))

    def field(self, name: str, value: object, expected: object = None) -> None:
        """One measured value, with what it was compared against.

        Printing the expectation next to the measurement is the whole trick: it
        is what turns "ancestors 10" from a number into an answer.
        """
        text = f"         {name:<22} {value}"
        if expected is not None:
            text += f"    expected {expected}"
        self.write(text)

    def note(self, text: str = "") -> None:
        if not str(text):
            self.write()
            return
        for line in str(text).splitlines():
            self.write(f"         {line}")

    def block(self, title: str, body: str, limit: int = 400) -> None:
        """Verbatim output, indented and bounded."""
        lines = body.splitlines()
        self.write(f"         {title}  ({len(lines)} lines)")
        shown = lines if len(lines) <= limit else lines[: limit // 2] + [
            f"... {len(lines) - limit} lines elided ..."
        ] + lines[-(limit // 2) :]
        for line in shown:
            self.write(f"         | {line}")

    def summary(self, rows: list[tuple[str, str, str, float, str]], blame: dict[str, int]) -> None:
        self.write("=" * self.width)
        self.write(" summary")
        self.write("=" * self.width)
        for number, title, outcome, seconds, why in rows:
            mark = _MARK[outcome].strip().upper()
            if self.colour and _COLOUR[outcome]:
                mark = f"{_COLOUR[outcome]}{mark}{_RESET}"
            self.write(f" {number:<6} {mark:<14} {seconds:>6.2f}s  {title}")
            if why:
                self.write(f"        {why}")
        self.write()
        self.write(
            f" checks  {self.counts[PASS]} passed  {self.counts[FAIL]} failed  "
            f"{self.counts[WARN]} warned  {self.counts[SKIP]} skipped"
        )
        if blame:
            for who, count in sorted(blame.items()):
                self.write(f" blame   {count} x {who:<12} {_BLAME_MEANING[who]}")


_BLAME_MEANING = {
    "code": "a regression in this project -- the stored capture is analysed offline",
    "upstream": "the live site no longer matches the capture; not this project's bug",
    "environment": "this machine: no network, no credentials, no capture",
    "harness": "a bug in the test harness itself",
}


class Timer:
    def __enter__(self):
        self.started = time.monotonic()
        return self

    def __exit__(self, *_):
        self.seconds = time.monotonic() - self.started
        return False

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started
