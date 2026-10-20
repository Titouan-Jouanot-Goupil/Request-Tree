"""FastAPI application: JSON API plus the built single-page frontend.

One service, one port. Uploading a HAR is an ordinary runtime API call -- no
rebuild, no restart, no container interaction.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import har, replay, search, store
from .config import BUILD_ID, DATA_DIR, MAX_UPLOAD_MB, STATIC_DIR
from .graph import build_view
from .models import HealthReport, SessionDetail, SessionMeta

log = logging.getLogger("request-tree")


@asynccontextmanager
async def lifespan(_: FastAPI):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log.info("request-tree build %s", BUILD_ID)
    removed = store.sweep()
    if removed:
        log.info("retention sweep removed %d session(s)", removed)
    yield


app = FastAPI(
    title="request-tree",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)


# ------------------------------------------------------------------------ API


@app.get("/api/health", response_model=HealthReport)
def health() -> HealthReport:
    return HealthReport(status="ok", sessions=len(store.list_sessions()), build=BUILD_ID)


@app.get("/api/sessions", response_model=list[SessionMeta])
def sessions() -> list[dict]:
    return store.list_sessions()


@app.post("/api/sessions", response_model=SessionMeta, status_code=201)
async def upload(file: UploadFile = File(...)) -> dict:
    limit = MAX_UPLOAD_MB * 1024 * 1024
    chunks: list[bytes] = []
    size = 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, f"file exceeds MAX_UPLOAD_MB ({MAX_UPLOAD_MB} MB)")
        chunks.append(chunk)
    if not size:
        raise HTTPException(400, "empty upload")
    try:
        return store.create(b"".join(chunks), file.filename or "capture.har")
    except har.HarParseError as exc:
        raise HTTPException(400, f"could not read HAR: {exc}") from exc


@app.get("/api/sessions/{session_id}", response_model=SessionDetail)
def session_detail(session_id: str) -> dict:
    try:
        meta = store.meta(session_id)
        entries = store.entries(session_id)
    except store.SessionNotFound:
        raise HTTPException(404, "unknown session") from None
    # Slim rows only: the timeline never needs headers or bodies.
    slim = [
        {
            key: entry[key]
            for key in (
                "id", "offsetMs", "timeMs", "method", "url", "host", "path", "status",
                "statusText", "mimeType", "resourceType", "responseSize", "aborted",
                "startedDateTime", "pageref",
            )
        }
        for entry in entries
    ]
    return {"meta": meta, "entries": slim}


@app.delete("/api/sessions/{session_id}", status_code=204, response_class=Response)
def session_delete(session_id: str) -> Response:
    try:
        store.delete(session_id)
    except store.SessionNotFound:
        raise HTTPException(404, "unknown session") from None
    return Response(status_code=204)


@app.get("/api/sessions/{session_id}/entries/{entry_id}")
def entry_detail(session_id: str, entry_id: int) -> dict:
    try:
        entries = store.entries(session_id)
    except store.SessionNotFound:
        raise HTTPException(404, "unknown session") from None
    if not 0 <= entry_id < len(entries):
        raise HTTPException(404, "unknown entry")

    graph = store.load_graph(session_id)
    detail = dict(entries[entry_id])
    detail["dependsOn"] = [
        edge.as_dict()
        for edges in graph.edges_of(entry_id).values()
        for edge in edges
    ]
    detail["dependents"] = [
        edge.as_dict()
        for child, parents in graph.parents.items()
        for parent, edges in parents.items()
        if parent == entry_id
        for edge in edges
    ][:200]
    return detail


@app.get("/api/sessions/{session_id}/graph")
def session_graph(
    session_id: str,
    target: int = Query(..., ge=0),
    mandatoryOnly: bool = False,
    includeStatic: bool = True,
) -> dict:
    try:
        graph = store.load_graph(session_id)
    except store.SessionNotFound:
        raise HTTPException(404, "unknown session") from None
    if not 0 <= target < len(graph.entries):
        raise HTTPException(404, "unknown target entry")
    return build_view(graph, target, mandatory_only=mandatoryOnly, include_static=includeStatic)


@app.get("/api/sessions/{session_id}/search")
def session_search(session_id: str, q: str = "") -> dict:
    """Entry ids matching a field-aware query. See app/search.py for the fields."""
    try:
        graph = store.load_graph(session_id)
    except store.SessionNotFound:
        raise HTTPException(404, "unknown session") from None
    try:
        ids, terms, where = search.search(graph.entries, graph.index.bodies, q)
    except search.SearchError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "ids": ids,
        "terms": [t.as_dict() for t in terms],
        "matches": {str(k): v for k, v in where.items()},
    }


@app.get("/api/search/fields")
def search_fields() -> dict:
    """The queryable fields, so the UI can document itself."""
    return {"fields": [{"name": n, "help": h} for n, h in search.FIELDS.items()]}


@app.get("/api/sessions/{session_id}/subtree.har")
def session_subtree_har(
    session_id: str,
    target: int = Query(..., ge=0),
    mandatoryOnly: bool = False,
    includeStatic: bool = True,
    scope: str = Query("tree", pattern="^(tree|chain|required)$"),
) -> JSONResponse:
    """Export the selected request's dependencies as a standalone .har."""
    try:
        graph = store.load_graph(session_id)
        log = store.raw_log(session_id)
    except store.SessionNotFound:
        raise HTTPException(404, "unknown session") from None
    if not 0 <= target < len(graph.entries):
        raise HTTPException(404, "unknown target entry")

    view = build_view(graph, target, mandatory_only=mandatoryOnly, include_static=includeStatic)
    ids = {
        "tree": [node["id"] for node in view["nodes"]],
        "chain": view["spine"],
        "required": view["requiredSet"],
    }[scope]
    if target not in ids:
        ids = [*ids, target]

    label = {
        "tree": "Every request the target depends on",
        "chain": "The mandatory chain leading to the target",
        "required": "The target's chain and everything it mandatorily depends on",
    }[scope]
    document = replay.as_har(log, ids, graph.entries[target].url, label)

    entry = graph.entries[target]
    stem = (entry.path.rsplit("/", 1)[-1] or entry.host or "subtree").replace('"', "")
    filename = f"request-tree-{scope}-{target}-{stem}.har"
    return JSONResponse(
        document,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/sessions/{session_id}/path.sh", response_class=PlainTextResponse)
def session_path_script(session_id: str, target: int = Query(..., ge=0)) -> str:
    try:
        graph = store.load_graph(session_id)
    except store.SessionNotFound:
        raise HTTPException(404, "unknown session") from None
    if not 0 <= target < len(graph.entries):
        raise HTTPException(404, "unknown target entry")
    spine, _ = graph.spine(target)
    # Run the chain together with everything it mandatorily depends on, so the
    # tokens a step needs are actually produced by a step the script performs.
    steps = sorted(graph.required_set(spine))
    return replay.as_curl_script(graph, steps, target, chain=spine)


# ------------------------------------------------------------- static frontend

if STATIC_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        """Serve built files, falling back to index.html for client-side routes."""
        candidate = (STATIC_DIR / full_path).resolve()
        if (
            full_path
            and STATIC_DIR.resolve() in candidate.parents
            and candidate.is_file()
        ):
            return FileResponse(candidate)
        index = STATIC_DIR / "index.html"
        if not index.is_file():
            raise HTTPException(404, "frontend not built")
        # The shell must never be cached: it names the hashed bundle, so a stale
        # copy pins an old build forever even after the image is rebuilt.
        return FileResponse(
            index,
            headers={"Cache-Control": "no-store, must-revalidate", "Pragma": "no-cache"},
        )
