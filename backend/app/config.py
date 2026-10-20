"""Runtime configuration, all overridable by environment variables."""
import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
STATIC_DIR = Path(os.environ.get("STATIC_DIR", "/srv/static"))

MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 256)
BODY_PREVIEW_KB = _int("BODY_PREVIEW_KB", 64)

# How far back to scan for the producer of a token. Measured on a real 356-entry
# SSO capture: median consumer->producer distance 1, p99 161. 500 keeps huge HARs
# linear without losing recall.
TOKEN_LOOKBACK = _int("TOKEN_LOOKBACK", 500)
MAX_BODY_SCAN = _int("MAX_BODY_SCAN", 4_000_000)

# 0 disables the retention sweep.
SESSION_RETENTION_DAYS = _int("SESSION_RETENTION_DAYS", 30)
