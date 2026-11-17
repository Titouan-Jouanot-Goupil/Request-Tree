"""Session persistence on the data volume.

One directory per uploaded HAR:

    /data/<session-id>/meta.json      name, counts, hosts, signals
    /data/<session-id>/entries.json   normalized entries + body previews
    /data/<session-id>/graph.json     edges, seeds
    /data/<session-id>/raw.har.gz     original upload, for re-analysis

Uploads are pure runtime data: nothing here requires rebuilding or restarting
the container, and sessions survive a restart because they live on the volume.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path

from . import har
from .config import BODY_PREVIEW_KB, DATA_DIR, SESSION_RETENTION_DAYS
from .graph import DependencyGraph
from .leaks import credential_leaks

_SAFE_ID = re.compile(r"^[0-9a-f]{32}$")

#: Re-analysing on every target click would cost ~0.15s per request. Selections
#: should feel instant, so keep the last few graphs in memory. Purely a cache:
#: dropping it only costs time, never correctness.
_CACHE_SIZE = 4
_cache: "OrderedDict[str, DependencyGraph]" = OrderedDict()
_cache_lock = threading.Lock()


def _cache_get(session_id: str) -> "DependencyGraph | None":
    with _cache_lock:
        if session_id in _cache:
            _cache.move_to_end(session_id)
            return _cache[session_id]
    return None


def _cache_put(session_id: str, graph: "DependencyGraph") -> None:
    with _cache_lock:
        _cache[session_id] = graph
        _cache.move_to_end(session_id)
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)


def _cache_drop(session_id: str) -> None:
    with _cache_lock:
        _cache.pop(session_id, None)


class SessionNotFound(KeyError):
    pass


def _dir(session_id: str) -> Path:
    if not _SAFE_ID.match(session_id or ""):
        raise SessionNotFound(session_id)
    return DATA_DIR / session_id


def _read_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _write_json(path: Path, payload: object) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, separators=(",", ":"))
    tmp.replace(path)


def create(raw: bytes, filename: str) -> dict:
    """Parse, analyse and persist an uploaded HAR. Returns its meta."""
    entries, log_meta = har.parse(raw)
    raw_entries = json.loads(raw.decode("utf-8-sig", "replace"))["log"]["entries"]
    graph = DependencyGraph(entries, raw_entries)

    session_id = uuid.uuid4().hex
    directory = DATA_DIR / session_id
    directory.mkdir(parents=True, exist_ok=True)

    limit = BODY_PREVIEW_KB * 1024
    entry_payload = []
    for i, entry in enumerate(entries):
        record = asdict(entry)
        body = graph.index.bodies[i]
        record["bodyPreview"] = body[:limit] if body else None
        record["bodyTruncated"] = bool(body) and len(body) > limit
        # The full request body is kept in memory for replay but is not worth
        # storing at full size for display; the inspector gets a short copy
        # under the name it already reads.
        post = record.pop("postText", None)
        record["postTextPreview"] = post[:4000] if post else None
        record["postTextTruncated"] = record["postTextTruncated"] or bool(
            post and len(post) > 4000
        )
        entry_payload.append(record)

    hosts: dict[str, int] = {}
    for entry in entries:
        hosts[entry.host] = hosts.get(entry.host, 0) + 1

    meta = {
        "id": session_id,
        "name": filename,
        "uploadedAt": time.time(),
        # Fingerprint of the bytes uploaded. Two instances showing different
        # results for "the same" capture are usually not running the same file.
        "sourceSha": hashlib.sha256(raw).hexdigest()[:16],
        "entryCount": len(entries),
        "hosts": sorted(hosts.items(), key=lambda kv: -kv[1]),
        "durationMs": max((e.offsetMs + e.timeMs for e in entries), default=0),
        "signals": graph.index.signals(entries),
        "seeds": [s.as_dict() for s in graph.seeds if s.is_auth][:50],
        "credentialLeaks": credential_leaks(entry_payload),
        **log_meta,
    }

    graph_payload = {
        "edges": [
            edge.as_dict()
            for child in sorted(graph.parents)
            for edges in graph.parents[child].values()
            for edge in edges
        ],
        "seeds": [s.as_dict() for s in graph.seeds],
    }

    _write_json(directory / "entries.json", entry_payload)
    _write_json(directory / "graph.json", graph_payload)
    _write_json(directory / "meta.json", meta)
    with gzip.open(directory / "raw.har.gz", "wb") as fh:
        fh.write(raw)
    _cache_put(session_id, graph)
    return meta


def list_sessions() -> list[dict]:
    if not DATA_DIR.exists():
        return []
    out = []
    for child in DATA_DIR.iterdir():
        if not child.is_dir():
            continue
        try:
            out.append(_read_json(child / "meta.json"))
        except Exception:
            continue  # half-written or hand-deleted session
    return sorted(out, key=lambda m: m.get("uploadedAt", 0), reverse=True)


def meta(session_id: str) -> dict:
    path = _dir(session_id) / "meta.json"
    if not path.exists():
        raise SessionNotFound(session_id)
    payload = _read_json(path)
    if "credentialLeaks" not in payload:
        # Uploaded before this check existed. A capture already on the volume is
        # exactly the one most likely to hold a password nobody noticed, so it
        # is checked the first time it is opened, and the answer kept.
        payload["credentialLeaks"] = credential_leaks(entries(session_id))
        _write_json(path, payload)
    return payload


def entries(session_id: str) -> list[dict]:
    path = _dir(session_id) / "entries.json"
    if not path.exists():
        raise SessionNotFound(session_id)
    return _read_json(path)


def graph_edges(session_id: str) -> dict:
    path = _dir(session_id) / "graph.json"
    if not path.exists():
        raise SessionNotFound(session_id)
    return _read_json(path)


def load_graph(session_id: str) -> DependencyGraph:
    """Rebuild the live graph from the stored raw HAR.

    Re-analysing costs ~0.15 s for a 356-entry capture, which keeps the stored
    format simple and lets heuristic changes apply to old uploads.
    """
    cached = _cache_get(session_id)
    if cached is not None:
        return cached
    path = _dir(session_id) / "raw.har.gz"
    if not path.exists():
        raise SessionNotFound(session_id)
    with gzip.open(path, "rb") as fh:
        raw = fh.read()
    parsed, _ = har.parse(raw)
    raw_entries = json.loads(raw.decode("utf-8-sig", "replace"))["log"]["entries"]
    graph = DependencyGraph(parsed, raw_entries)
    _cache_put(session_id, graph)
    return graph


def source_sha(session_id: str) -> str:
    """Hash of the uploaded bytes, computed on demand for older sessions."""
    stored = meta(session_id).get("sourceSha")
    if stored:
        return stored
    path = _dir(session_id) / "raw.har.gz"
    if not path.exists():
        return ""
    with gzip.open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()[:16]


def raw_log(session_id: str) -> dict:
    """The original ``log`` object as uploaded.

    Read on demand rather than cached: exporting is rare, and keeping a 14 MB
    capture's parsed JSON resident per session would dwarf everything else.
    """
    path = _dir(session_id) / "raw.har.gz"
    if not path.exists():
        raise SessionNotFound(session_id)
    with gzip.open(path, "rb") as fh:
        raw = fh.read()
    return json.loads(raw.decode("utf-8-sig", "replace"))["log"]


def delete(session_id: str) -> None:
    directory = _dir(session_id)
    if not directory.exists():
        raise SessionNotFound(session_id)
    _cache_drop(session_id)
    shutil.rmtree(directory, ignore_errors=True)


def sweep() -> int:
    """Drop sessions older than the retention window. 0 days disables it."""
    if SESSION_RETENTION_DAYS <= 0 or not DATA_DIR.exists():
        return 0
    cutoff = time.time() - SESSION_RETENTION_DAYS * 86400
    removed = 0
    for child in DATA_DIR.iterdir():
        if not child.is_dir():
            continue
        try:
            if _read_json(child / "meta.json").get("uploadedAt", 0) < cutoff:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except Exception:
            continue
    return removed
