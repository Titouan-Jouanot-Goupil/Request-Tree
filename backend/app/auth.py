"""Admin accounts and the sign-in cookie.

Only admins can use the app, and admins are only ever made from the command
line inside the container (see app/admin_cli.py) -- there is deliberately no
sign-up route. Everything lives on the data volume next to the captures:

    /data/admins.json     {"<username>": "<scrypt hash>"}
    /data/.secret_key     signs the session cookie; created on first use

A session is a signed cookie holding the username and an expiry. Nothing is
stored server-side, but every request re-checks that the username is still an
admin, so deleting an admin signs them out everywhere at once.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request

from . import config

COOKIE = "rt_session"

_USERNAME_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-@")
MIN_PASSWORD = 10

# scrypt at these parameters costs ~50 ms and 16 MB per check: cheap for one
# sign-in, expensive for anyone guessing.
_N, _R, _P = 2**14, 8, 1

_lock = threading.Lock()


class AdminError(ValueError):
    pass


# ---------------------------------------------------------------- storage


def _admins_path() -> Path:
    # Read at call time: tests point config.DATA_DIR at a temp directory.
    return config.DATA_DIR / "admins.json"


def _load() -> dict[str, str]:
    path = _admins_path()
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _save(admins: dict[str, str]) -> None:
    path = _admins_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(admins, fh, indent=2, sort_keys=True)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _secret() -> bytes:
    path = config.DATA_DIR / ".secret_key"
    with _lock:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(secrets.token_bytes(32))
        return path.read_bytes()


# ---------------------------------------------------------------- passwords


def _hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${digest.hex()}"


def _verify(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        computed = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(computed.hex(), digest)


#: Compared against when the username is unknown, so a wrong username costs the
#: same time as a wrong password and does not reveal which admins exist.
_DUMMY = _hash(secrets.token_hex(16))


# ---------------------------------------------------------------- admins


def list_admins() -> list[str]:
    return sorted(_load())


def set_admin(username: str, password: str, *, must_exist: bool | None = None) -> None:
    """Create or update an admin. must_exist: True = update only, False = create only."""
    if not username or not set(username) <= _USERNAME_CHARS or len(username) > 64:
        raise AdminError("username: 1-64 characters, letters, digits and . _ - @ only")
    if len(password) < MIN_PASSWORD:
        raise AdminError(f"password must be at least {MIN_PASSWORD} characters")
    with _lock:
        admins = _load()
        if must_exist is True and username not in admins:
            raise AdminError(f"no admin named {username!r}")
        if must_exist is False and username in admins:
            raise AdminError(f"admin {username!r} already exists")
        admins[username] = _hash(password)
        _save(admins)


def delete_admin(username: str) -> None:
    with _lock:
        admins = _load()
        if username not in admins:
            raise AdminError(f"no admin named {username!r}")
        del admins[username]
        _save(admins)


def check_password(username: str, password: str) -> bool:
    stored = _load().get(username)
    ok = _verify(password, stored or _DUMMY)
    return ok and stored is not None


# ---------------------------------------------------------------- the cookie


def _sign(payload: bytes) -> str:
    return hmac.new(_secret(), payload, hashlib.sha256).hexdigest()


def issue(username: str) -> str:
    expires = int(time.time()) + config.AUTH_SESSION_HOURS * 3600
    payload = base64.urlsafe_b64encode(json.dumps([username, expires]).encode()).decode()
    return f"{payload}.{_sign(payload.encode())}"


def read(token: str | None) -> str | None:
    """The admin a cookie belongs to, or None if it is forged, expired or revoked."""
    if not token or "." not in token:
        return None
    payload, signature = token.rsplit(".", 1)
    if not hmac.compare_digest(_sign(payload.encode()), signature):
        return None
    try:
        username, expires = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, TypeError):
        return None
    if expires < time.time() or username not in _load():
        return None
    return username


def require_admin(request: Request) -> str:
    """FastAPI dependency guarding every route except sign-in and health."""
    username = read(request.cookies.get(COOKIE))
    if username is None:
        raise HTTPException(401, "sign in required")
    return username
