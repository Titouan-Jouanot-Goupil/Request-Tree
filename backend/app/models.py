"""Response schemas. Kept loose on purpose: the graph payload is assembled by
``graph.build_view`` and shipped as-is rather than re-validated field by field."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class SessionMeta(BaseModel):
    id: str
    name: str
    uploadedAt: float
    #: Hash of the uploaded bytes; see /api/diagnostics.
    sourceSha: str = ""
    entryCount: int
    hosts: list[Any] = []
    durationMs: float = 0
    signals: dict = {}
    seeds: list[dict] = []
    harVersion: str | None = None
    creator: str | None = None
    creatorVersion: str | None = None
    browser: str | None = None
    pages: list[dict] = []
    #: Requests whose fields look like a real password: where, never the value.
    credentialLeaks: list[dict] = []


class SessionDetail(BaseModel):
    meta: SessionMeta
    entries: list[dict]


class HealthReport(BaseModel):
    status: str
    sessions: int
    #: Fingerprint of the running code; see config.build_id().
    build: str
    #: False when this instance fails its own analysis check -- in practice,
    #: when it is running code older than it should be. See app/selftest.py.
    selfTestOk: bool = True
    failedChecks: list[str] = []


class LoginRequest(BaseModel):
    username: str
    password: str
