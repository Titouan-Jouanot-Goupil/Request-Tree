"""Response schemas. Kept loose on purpose: the graph payload is assembled by
``graph.build_view`` and shipped as-is rather than re-validated field by field."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class SessionMeta(BaseModel):
    id: str
    name: str
    uploadedAt: float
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


class SessionDetail(BaseModel):
    meta: SessionMeta
    entries: list[dict]


class HealthReport(BaseModel):
    status: str
    sessions: int
    #: Fingerprint of the running code; see config.build_id().
    build: str
