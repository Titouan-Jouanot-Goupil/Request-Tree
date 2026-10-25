import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

FIXTURES = Path(__file__).parent / "fixtures"
PROJECT = BACKEND.parent


def real_captures(root: Path = PROJECT) -> list[Path]:
    """Real captures on this machine, newest-looking name last.

    They are never vendored: a capture holds live session cookies and, because
    browsers do not reliably scrub the login form, the password that was typed
    into it. ``captures/`` is where the business tests keep them and is the
    preferred location; the project root is still honoured because that is where
    this project kept its one capture before ``captures/`` existed.
    """
    return sorted([*root.glob("*.har"), *(root / "captures").glob("*.har")])


def capture_of_host(host: str, root: Path = PROJECT) -> Path | None:
    """The available capture that recorded ``host``, if any.

    Captures accumulate -- one per workflow under test -- so a test that asserts
    facts about one particular site has to say which it means. Picking the first
    file in the directory worked while there was only ever one, and silently
    tested the wrong capture the moment a second arrived.

    Matched on the raw bytes rather than by parsing: this runs at import time to
    decide whether to skip, and parsing every capture to answer that would cost
    seconds before a single test ran.
    """
    needle = host.encode()
    for path in real_captures(root):
        with path.open("rb") as handle:
            # Carry the tail of each chunk forward, so a match straddling a
            # boundary is still seen. Seeking backwards instead would re-read the
            # same bytes forever once the remainder is shorter than the needle.
            tail = b""
            while chunk := handle.read(1 << 20):
                if needle in tail + chunk:
                    return path
                tail = chunk[-len(needle) :]
    return None


#: Tests that need a real capture skip when there is none.
REAL_HAR = next(iter(real_captures()), None)


@pytest.fixture
def load():
    from app import har
    from app.graph import DependencyGraph

    def _load(name):
        path = name if isinstance(name, Path) else FIXTURES / name
        raw = path.read_bytes()
        entries, meta = har.parse(raw)
        raw_entries = json.loads(raw.decode("utf-8-sig", "replace"))["log"]["entries"]
        return entries, DependencyGraph(entries, raw_entries), meta

    return _load


@pytest.fixture
def find():
    def _find(entries, needle):
        matches = [i for i, e in enumerate(entries) if needle in e.url]
        assert matches, f"no entry matching {needle!r}"
        return matches[-1]

    return _find
