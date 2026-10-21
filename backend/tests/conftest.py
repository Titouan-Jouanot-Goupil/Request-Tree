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
