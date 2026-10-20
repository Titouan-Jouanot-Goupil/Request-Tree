import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

FIXTURES = Path(__file__).parent / "fixtures"
#: The real capture lives in the project root, not in fixtures: it contains live
#: credentials. Tests that use it skip when it is absent.
REAL_HAR = next(iter(sorted(BACKEND.parent.glob("*.har"))), None)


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
