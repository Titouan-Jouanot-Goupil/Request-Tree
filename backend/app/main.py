"""FastAPI application: JSON API plus the built single-page frontend.

One service, one port. Uploading a HAR is an ordinary runtime API call -- no
rebuild, no restart, no container interaction.
"""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Query, Response, UploadFile
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles

from . import auth, har, replay, search, selftest, store
from . import config as config_module
from .config import (
    AUTH_COOKIE_SECURE,
    AUTH_SESSION_HOURS,
    BASE_PATH,
    BUILD_ID,
    DATA_DIR,
    MAX_UPLOAD_MB,
    STATIC_DIR,
)
from .graph import build_view
from .models import HealthReport, LoginRequest, SessionDetail, SessionMeta

log = logging.getLogger("request-tree")


@asynccontextmanager
async def lifespan(_: FastAPI):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log.info("request-tree build %s", BUILD_ID)
    report = selftest.run()
    if not report.get("ok"):
        log.error(
            "SELF-CHECK FAILED (%s) -- this build is analysing captures incorrectly, "
            "which almost always means it was built from stale sources",
            ", ".join(name for name, ok in report.get("checks", {}).items() if not ok)
            or report.get("error", "unknown"),
        )
    removed = store.sweep()
    if removed:
        log.info("retention sweep removed %d session(s)", removed)
    yield


#: Routes live on this app. When BASE_PATH is set it is mounted inside an outer
#: app at the end of this module, so every route answers under the prefix.
api = FastAPI(
    title="request-tree",
    # Served below behind the admin check instead.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=None if BASE_PATH else lifespan,
)
app = api

#: Every route but sign-in, health and the static shell carries this. Only
#: admins can use the app; see app/auth.py.
ADMIN = [Depends(auth.require_admin)]


# ------------------------------------------------------------------------ API


@app.get("/api/health", response_model=HealthReport)
def health() -> HealthReport:
    report = selftest.run()
    return HealthReport(
        status="ok",
        sessions=len(store.list_sessions()),
        build=BUILD_ID,
        selfTestOk=bool(report.get("ok")),
        failedChecks=[name for name, ok in report.get("checks", {}).items() if not ok],
    )


@app.get("/api/diagnostics", dependencies=ADMIN)
def diagnostics(target: int | None = None) -> dict:
    """Everything needed to compare two instances that disagree.

    Run it against both and diff the output: a differing ``build`` means one is
    not running the code you think it is; a differing ``sourceSha`` means they
    are analysing different files; the same values with different ``spine``
    means a genuine bug worth reporting.
    """
    report = []
    checks = selftest.run()
    for meta in store.list_sessions():
        row = {
            "id": meta["id"],
            "name": meta["name"],
            "entryCount": meta["entryCount"],
            "sourceSha": store.source_sha(meta["id"]),
            "signals": meta.get("signals", {}),
        }
        try:
            graph = store.load_graph(meta["id"])
            # What the engine actually saw and built. If two instances agree on
            # the file but disagree on these, the difference is in the analysis,
            # not the upload -- and the counts say which part of it.
            kinds: dict[str, int] = {}
            for parents in graph.parents.values():
                for edges in parents.values():
                    for edge in edges:
                        kinds[edge.kind] = kinds.get(edge.kind, 0) + 1
            row["analysis"] = {
                "bodiesScanned": sum(1 for b in graph.index.bodies if b),
                "bodyBytes": sum(len(b) for b in graph.index.bodies),
                "cookieSetters": len(graph.index.cookie_setters),
                "authSeeds": sorted(s.index for s in graph.seeds if s.is_auth),
                "edgeKinds": dict(sorted(kinds.items())),
            }
        except Exception as exc:
            row["analysis"] = {"error": str(exc)}

        if target is not None:
            try:
                graph = store.load_graph(meta["id"])
                if 0 <= target < len(graph.entries):
                    spine, label = graph.spine(target)
                    row["target"] = {
                        "index": target,
                        "url": graph.entries[target].url,
                        "spine": len(spine),
                        "required": len(graph.required_set(spine)),
                        "ancestors": len(graph.ancestors(target)),
                        "root": label,
                        "startsAt": graph.entries[spine[0]].url if spine else None,
                    }
                else:
                    row["target"] = {"index": target, "error": "out of range"}
            except Exception as exc:  # a broken session must not hide the rest
                row["target"] = {"index": target, "error": str(exc)}
        report.append(row)
    import platform
    import sys

    return {
        "build": BUILD_ID,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "config": {
            "tokenLookback": config_module.TOKEN_LOOKBACK,
            "maxBodyScan": config_module.MAX_BODY_SCAN,
            "bodyPreviewKb": config_module.BODY_PREVIEW_KB,
            "maxUploadMb": MAX_UPLOAD_MB,
        },
        "selfTest": checks,
        "sessions": report,
    }


@app.get("/api/sessions", response_model=list[SessionMeta], dependencies=ADMIN)
def sessions() -> list[dict]:
    return store.list_sessions()


@app.post("/api/sessions", response_model=SessionMeta, status_code=201, dependencies=ADMIN)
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


@app.get("/api/sessions/{session_id}", response_model=SessionDetail, dependencies=ADMIN)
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


@app.delete("/api/sessions/{session_id}", status_code=204, response_class=Response, dependencies=ADMIN)
def session_delete(session_id: str) -> Response:
    try:
        store.delete(session_id)
    except store.SessionNotFound:
        raise HTTPException(404, "unknown session") from None
    return Response(status_code=204)


@app.get("/api/sessions/{session_id}/entries/{entry_id}", dependencies=ADMIN)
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


@app.get("/api/sessions/{session_id}/graph", dependencies=ADMIN)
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


@app.get("/api/sessions/{session_id}/search", dependencies=ADMIN)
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


@app.get("/api/search/fields", dependencies=ADMIN)
def search_fields() -> dict:
    """The queryable fields, so the UI can document itself."""
    return {"fields": [{"name": n, "help": h} for n, h in search.FIELDS.items()]}


@app.get("/api/sessions/{session_id}/subtree.har", dependencies=ADMIN)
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


@app.get("/api/sessions/{session_id}/path.sh", response_class=PlainTextResponse, dependencies=ADMIN)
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


# ----------------------------------------------------------------------- auth


def _cookie_path() -> str:
    return f"{BASE_PATH}/" if BASE_PATH else "/"


@app.post("/api/auth/login")
def login(body: LoginRequest, response: Response) -> dict:
    """Admins only. There is no sign-up: accounts are made with app.admin_cli."""
    if not auth.check_password(body.username, body.password):
        log.warning("failed sign-in for %r", body.username[:64])
        raise HTTPException(401, "wrong username or password")
    response.set_cookie(
        auth.COOKIE,
        auth.issue(body.username),
        max_age=AUTH_SESSION_HOURS * 3600,
        path=_cookie_path(),
        httponly=True,
        secure=AUTH_COOKIE_SECURE,
        samesite="strict",
    )
    return {"username": body.username}


@app.post("/api/auth/logout", status_code=204, response_class=Response)
def logout() -> Response:
    response = Response(status_code=204)
    response.delete_cookie(auth.COOKIE, path=_cookie_path())
    return response


@app.get("/api/auth/me")
def me(username: str = Depends(auth.require_admin)) -> dict:
    return {"username": username}


@app.get("/api/openapi.json", include_in_schema=False, dependencies=ADMIN)
def openapi() -> dict:
    return get_openapi(title=api.title, version=api.version, routes=api.routes)


@app.get("/api/docs", include_in_schema=False, dependencies=ADMIN)
def docs() -> HTMLResponse:
    return get_swagger_ui_html(openapi_url=f"{BASE_PATH}/api/openapi.json", title=api.title)


# ------------------------------------------------------------- static frontend

def _index_html(index: Path) -> str:
    """The shell, told where it is mounted.

    The bundle is built with relative asset URLs, so a <base> tag is enough to
    make every asset resolve under the prefix, and the same image works at any
    sub-path without being rebuilt. The explicit global is what the API client
    uses, so its requests do not depend on <base> resolution rules.
    """
    html = index.read_text(encoding="utf-8")
    prefix = f"{BASE_PATH}/" if BASE_PATH else "/"
    injected = (
        f'<base href="{prefix}">'
        f'<script>window.__BASE_PATH__={json.dumps(BASE_PATH)}</script>'
    )
    marker = "<head>"
    if marker in html:
        return html.replace(marker, marker + injected, 1)
    return injected + html


if STATIC_DIR.is_dir():
    api.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

    @api.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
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
        return HTMLResponse(
            _index_html(index),
            headers={"Cache-Control": "no-store, must-revalidate", "Pragma": "no-cache"},
        )


# ------------------------------------------------------------- reverse proxy

if BASE_PATH:
    # nginx with `proxy_pass http://host:port;` (no trailing URI) forwards the
    # original path untouched, so the app itself has to answer under the prefix.
    # Mounting is explicit and version-proof; root_path has meant subtly
    # different things across Starlette and uvicorn releases.
    app = FastAPI(
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.mount(BASE_PATH, api)

    @app.get("/", include_in_schema=False)
    def _to_base() -> RedirectResponse:
        return RedirectResponse(f"{BASE_PATH}/")
