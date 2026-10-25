"""HAR parsing and normalization.

Tolerant of every exporter we have seen: Firefox, Chrome/Edge (``_initiator``,
``_resourceType``), Safari, Charles, Fiddler, mitmproxy, Insomnia. Fields that
one exporter omits must never raise.

The HAR entry index is the entry id everywhere in this project.
"""
from __future__ import annotations

import base64
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from .config import MAX_BODY_SCAN, MAX_POST_TEXT

#: Mime types whose base64 payload is worth decoding. Binary payloads never
#: carry tokens, so decoding them would only waste time and memory.
TEXTUAL_MIME = re.compile(r"text/|json|javascript|xml|urlencoded|html|graphql|csv")

REDIRECT_STATUSES = (301, 302, 303, 307, 308)

_MIME_TO_TYPE = (
    ("html", "document"),
    ("javascript", "script"),
    ("json", "xhr"),
    ("css", "style"),
    ("image/", "image"),
    ("font", "font"),
    ("video/", "media"),
    ("audio/", "media"),
)


def normalize_url(url: str) -> str:
    """Key for deciding whether two URLs address the same resource.

    A trailing bare "?" means exactly what no query means, but it does not
    survive a round trip through urlsplit/urlunsplit -- the split result records
    an empty query, and the "?" cannot be reconstructed from it. Whether
    ``urljoin`` preserves it has varied between Python versions, so comparing
    raw URL strings made edge detection depend on the interpreter: the same
    capture analysed under two Pythons produced different graphs. Compare
    normalized forms instead.
    """
    while url and url[-1] in "?#":
        url = url[:-1]
    return url


def header(headers: list[dict] | None, name: str) -> str | None:
    """First header matching ``name`` (case-insensitive)."""
    lowered = name.lower()
    for h in headers or []:
        if (h.get("name") or "").lower() == lowered:
            return h.get("value")
    return None


def headers_all(headers: list[dict] | None, name: str) -> list[str]:
    lowered = name.lower()
    return [
        h.get("value") or ""
        for h in headers or []
        if (h.get("name") or "").lower() == lowered
    ]


def body_text(entry: dict) -> str:
    """Response body as text, or '' when there is nothing scannable.

    Only base64 decoding is gated on the mime type. ``content.text`` that is not
    base64-encoded is already a string and must be returned whatever the mime
    says -- aborted requests (``status: 0``) often have an empty mimeType while
    still carrying the body that produced the next request's token.
    """
    content = entry.get("response", {}).get("content") or {}
    text = content.get("text")
    if not text:
        return ""
    if content.get("encoding") == "base64":
        if not TEXTUAL_MIME.search(content.get("mimeType") or ""):
            return ""
        try:
            text = base64.b64decode(text).decode("utf-8", "replace")
        except Exception:
            return ""
    return text[:MAX_BODY_SCAN]


def resource_type(entry: dict) -> str:
    """document / frame / script / style / image / font / xhr / media / other."""
    dest = header(entry.get("request", {}).get("headers"), "sec-fetch-dest")
    if dest and dest not in ("empty", "unknown"):
        return "frame" if dest == "iframe" else dest
    chrome = entry.get("_resourceType")
    if chrome:
        return {"fetch": "xhr", "stylesheet": "style"}.get(chrome, chrome)
    mime = (entry.get("response", {}).get("content") or {}).get("mimeType") or ""
    for needle, kind in _MIME_TO_TYPE:
        if needle in mime:
            return kind
    if header(entry.get("request", {}).get("headers"), "x-requested-with") == "XMLHttpRequest":
        return "xhr"
    return "other"


def redirect_target(entry: dict) -> str | None:
    """Absolute URL this response redirects to, if it is a redirect."""
    response = entry.get("response") or {}
    if response.get("status") not in REDIRECT_STATUSES:
        return None
    location = header(response.get("headers"), "location") or response.get("redirectURL")
    if not location:
        return None
    try:
        return normalize_url(urllib.parse.urljoin(entry["request"]["url"], location))
    except Exception:
        return None


def query_pairs(request: dict, url: str) -> list[dict]:
    """Query parameters, from the export or from the URL itself.

    HAR 1.2 says an exporter must list these, and the browsers do. Not every
    tool that writes a HAR does, though, and a request whose query is only in
    its URL would otherwise carry no values at all -- so every ticket, code and
    token passed as a query parameter would stop being traceable, which looks
    exactly like a capture with no dependencies in it.
    """
    listed = [
        {"name": q.get("name") or "", "value": q.get("value") or ""}
        for q in (request.get("queryString") or [])
        if isinstance(q, dict)
    ]
    if listed:
        return listed
    query = urllib.parse.urlsplit(url).query
    if not query:
        return []
    return [
        {"name": name, "value": value}
        for name, value in urllib.parse.parse_qsl(query, keep_blank_values=True)
    ]


def post_params(entry: dict) -> list[dict]:
    """Request body parameters, whatever the encoding.

    urlencoded and multipart come straight from ``postData.params``; JSON bodies
    are walked so that every string leaf becomes a named value (so a bearer token
    nested in a JSON response can be matched later); anything else is ignored
    here and kept only as a text preview.
    """
    post = entry.get("request", {}).get("postData") or {}
    mime = post.get("mimeType") or ""
    out: list[dict] = []

    if post.get("params"):
        for p in post["params"]:
            # multipart file parts carry no useful value, only a filename
            out.append(
                {
                    "name": p.get("name") or "",
                    "value": p.get("value") or "",
                    "fileName": p.get("fileName"),
                }
            )
        return out

    text = post.get("text")
    if not text:
        return out

    if "json" in mime or text.lstrip()[:1] in ("{", "["):
        try:
            parsed = json.loads(text)
        except Exception:
            return out

        def walk(node: Any, key: str = "$") -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    walk(v, k)
            elif isinstance(node, list):
                for v in node:
                    walk(v, key)
            elif isinstance(node, str):
                out.append({"name": key, "value": node, "fileName": None})

        walk(parsed)
        return out

    if "urlencoded" in mime or "=" in text[:200]:
        for k, v in urllib.parse.parse_qsl(text):
            out.append({"name": k, "value": v, "fileName": None})
    return out


@dataclass
class Entry:
    """One normalized request/response pair. ``id`` is the HAR entry index."""

    id: int
    startedDateTime: str
    offsetMs: float
    timeMs: float
    method: str
    url: str
    scheme: str
    host: str
    path: str
    query: list[dict]
    httpVersion: str
    reqHeaders: list[dict]
    reqCookies: list[dict]
    postMime: str | None
    postParams: list[dict]
    #: The request body as captured. Generously capped rather than previewed:
    #: this is what a replay sends, and a body cut in half is not a shorter
    #: request, it is an invalid one. The inspector gets a short copy of it,
    #: made at store time -- the same split already used for response bodies.
    postText: str | None
    postTextTruncated: bool
    status: int
    statusText: str
    respHeaders: list[dict]
    respCookies: list[dict]
    mimeType: str
    resourceType: str
    bodySize: int
    responseSize: int
    redirectURL: str | None
    pageref: str | None
    aborted: bool
    timings: dict = field(default_factory=dict)

    def slim(self) -> dict:
        """The subset the timeline needs; bodies and headers stay server-side."""
        return {
            "id": self.id,
            "offsetMs": self.offsetMs,
            "timeMs": self.timeMs,
            "method": self.method,
            "url": self.url,
            "host": self.host,
            "path": self.path,
            "status": self.status,
            "statusText": self.statusText,
            "mimeType": self.mimeType,
            "resourceType": self.resourceType,
            "responseSize": self.responseSize,
            "aborted": self.aborted,
            "startedDateTime": self.startedDateTime,
            "pageref": self.pageref,
        }


class HarParseError(ValueError):
    pass


def parse(raw: bytes | str) -> tuple[list[Entry], dict]:
    """Parse HAR bytes into normalized entries plus log metadata.

    Raises HarParseError on anything that is not a HAR.
    """
    if isinstance(raw, bytes):
        # Some exporters emit a UTF-8 BOM.
        raw = raw.decode("utf-8-sig", "replace")
    try:
        doc = json.loads(raw)
    except Exception as exc:
        raise HarParseError(f"not valid JSON: {exc}") from exc
    if not isinstance(doc, dict) or "log" not in doc:
        raise HarParseError("missing top-level 'log' object -- not a HAR file")
    log = doc["log"] or {}
    raw_entries = log.get("entries")
    if not isinstance(raw_entries, list):
        raise HarParseError("'log.entries' is missing or not a list")
    if not raw_entries:
        raise HarParseError("HAR contains no entries")

    entries = [_normalize(i, e) for i, e in enumerate(raw_entries)]

    # Timeline offsets are relative to the earliest request that has a timestamp.
    stamps = [e.offsetMs for e in entries if e.offsetMs is not None]
    base = min(stamps) if stamps else 0.0
    for e in entries:
        e.offsetMs = round((e.offsetMs or base) - base, 3)

    meta = {
        "harVersion": log.get("version"),
        "creator": (log.get("creator") or {}).get("name"),
        "creatorVersion": (log.get("creator") or {}).get("version"),
        "browser": (log.get("browser") or {}).get("name"),
        "pages": [
            {
                "id": p.get("id"),
                "title": p.get("title"),
                "startedDateTime": p.get("startedDateTime"),
            }
            for p in (log.get("pages") or [])
            if isinstance(p, dict)
        ],
    }
    return entries, meta


def _epoch_ms(stamp: str | None) -> float | None:
    if not stamp:
        return None
    import datetime

    text = stamp.strip()
    # fromisoformat in 3.12 handles offsets and 'Z'
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000
    except Exception:
        return None


def _normalize(index: int, raw: dict) -> Entry:
    raw = raw if isinstance(raw, dict) else {}
    request = raw.get("request") or {}
    response = raw.get("response") or {}
    content = response.get("content") or {}

    url = request.get("url") or ""
    try:
        split = urllib.parse.urlsplit(url)
        scheme, host, path = split.scheme, split.netloc, split.path or "/"
    except Exception:
        scheme, host, path = "", "", url

    status = response.get("status")
    status = status if isinstance(status, int) else 0

    post = request.get("postData") or {}
    post_text = post.get("text")

    body = content.get("text") or ""
    return Entry(
        id=index,
        startedDateTime=raw.get("startedDateTime") or "",
        offsetMs=_epoch_ms(raw.get("startedDateTime")),
        timeMs=float(raw.get("time") or 0),
        method=(request.get("method") or "GET").upper(),
        url=url,
        scheme=scheme,
        host=host,
        path=path,
        query=query_pairs(request, url),
        httpVersion=request.get("httpVersion") or "",
        reqHeaders=[h for h in (request.get("headers") or []) if isinstance(h, dict)],
        reqCookies=[
            {"name": c.get("name") or "", "value": str(c.get("value") or "")}
            for c in (request.get("cookies") or [])
            if isinstance(c, dict)
        ],
        postMime=post.get("mimeType"),
        postParams=post_params(raw),
        postText=post_text[:MAX_POST_TEXT] if post_text else None,
        postTextTruncated=bool(post_text) and len(post_text) > MAX_POST_TEXT,
        status=status,
        statusText=response.get("statusText") or "",
        respHeaders=[h for h in (response.get("headers") or []) if isinstance(h, dict)],
        respCookies=[
            {"name": c.get("name") or "", "value": str(c.get("value") or "")}
            for c in (response.get("cookies") or [])
            if isinstance(c, dict)
        ],
        mimeType=content.get("mimeType") or "",
        resourceType=resource_type(raw),
        bodySize=int(response.get("bodySize") or 0),
        responseSize=int(content.get("size") or 0) or len(body),
        redirectURL=redirect_target(raw),
        pageref=raw.get("pageref"),
        # status 0 means the capture is incomplete (aborted / still in flight).
        # These entries are kept: in real captures they carry pivotal bodies.
        aborted=status == 0,
        timings=raw.get("timings") or {},
    )
