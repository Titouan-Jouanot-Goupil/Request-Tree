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


def _base_path(raw: str) -> str:
    """Normalize a sub-path to "" or "/prefix".

    Set this when the app is served under a sub-path by a reverse proxy that
    does *not* strip it -- which is what nginx does when `proxy_pass` has no
    trailing URI:

        location /reverse { proxy_pass http://127.0.0.1:8081; }

    With a trailing slash on proxy_pass nginx strips the prefix instead, and
    then BASE_PATH must be left empty.
    """
    raw = (raw or "").strip().strip('"').strip("'")
    if not raw or raw == "/":
        return ""
    return "/" + raw.strip("/")


#: Sub-path this instance is served under, e.g. "/reverse". Empty means root.
BASE_PATH = _base_path(os.environ.get("BASE_PATH", ""))

MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 256)
BODY_PREVIEW_KB = _int("BODY_PREVIEW_KB", 64)

# How far back to scan for the producer of a token. Measured on a real 356-entry
# SSO capture: median consumer->producer distance 1, p99 161. 500 keeps huge HARs
# linear without losing recall.
TOKEN_LOOKBACK = _int("TOKEN_LOOKBACK", 500)
MAX_BODY_SCAN = _int("MAX_BODY_SCAN", 4_000_000)

# Largest request body kept verbatim, in bytes. This is the body a generated
# replay script sends, so the limit is about memory rather than display: a
# truncated body is an invalid request, not a smaller one. 256 KB covers form
# posts, JSON payloads and the base64 blobs real applications send.
MAX_POST_TEXT = _int("MAX_POST_TEXT", 262_144)

# 0 disables the retention sweep.
SESSION_RETENTION_DAYS = _int("SESSION_RETENTION_DAYS", 30)

# How long an admin stays signed in.
AUTH_SESSION_HOURS = _int("AUTH_SESSION_HOURS", 12)
# Send the sign-in cookie over HTTPS only. Turn on when the reverse proxy in
# front serves HTTPS; leave off for plain http://localhost.
AUTH_COOKIE_SECURE = os.environ.get("AUTH_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")


def build_id() -> str:
    """A short fingerprint of the code actually running.

    Computed from the server sources and the name of the built frontend bundle,
    so it changes whenever either does. The point is to be able to tell at a
    glance whether a container is running the image you think it is -- a stale
    image and a cached bundle look identical from the outside otherwise.
    """
    import hashlib

    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(path.read_bytes())
    assets = STATIC_DIR / "assets"
    if assets.is_dir():
        for name in sorted(item.name for item in assets.iterdir()):
            digest.update(name.encode())
    return digest.hexdigest()[:12]


BUILD_ID = os.environ.get("BUILD_ID") or build_id()
