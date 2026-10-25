"""Extraction of the values a request consumes and a response produces.

This is what makes the analysis flow-agnostic: rather than recognising CAS, SAML,
OAuth or any other protocol, we track *where each value came from*. A request that
carries a value which only exists because an earlier response emitted it depends
on that response, whatever the protocol is called.
"""
from __future__ import annotations

import collections
import html
import math
import urllib.parse

from . import har

#: Request headers whose value is a credential or anti-forgery token worth tracing.
TOKEN_HEADERS = {
    "authorization",
    "proxy-authorization",
    "x-csrf-token",
    "x-xsrf-token",
    "x-csrftoken",
    "x-auth-token",
    "x-auth",
    "x-access-token",
    "x-session-token",
    "x-api-key",
    "api-key",
    "apikey",
    "x-amz-security-token",
    "x-goog-authuser",
    "x-sap-token",
    "x-okapi-token",
}

#: A value shorter than this, or flatter than this, is too common to attribute.
MIN_TOKEN_LEN = 10
MIN_TOKEN_ENTROPY = 2.6
#: Only the first N chars are used for matching; enough to be unique, cheap to scan.
MATCH_PREFIX = 200


def entropy(value: str) -> float:
    """Shannon entropy in bits per character."""
    if not value:
        return 0.0
    counts = collections.Counter(value)
    length = len(value)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def is_token_like(value: str) -> bool:
    """Whether a value is distinctive enough that finding it elsewhere means something."""
    return len(value) >= MIN_TOKEN_LEN and entropy(value) >= MIN_TOKEN_ENTROPY


def consumed_values(entry: har.Entry) -> list[tuple[str, str, str]]:
    """``(location, name, value)`` for every value this request sends.

    Cookies are deliberately excluded: they get their own, more precise edge kind
    from ``Set-Cookie``. Including them here produced 784 noisy duplicate edges
    instead of 30 clean ones on a real capture.
    """
    out: list[tuple[str, str, str]] = []

    for q in entry.query:
        out.append(("query", q["name"], q["value"]))

    # OAuth implicit flows hand back #access_token=... in the fragment.
    fragment = urllib.parse.urlsplit(entry.url).fragment
    if fragment and "=" in fragment:
        for k, v in urllib.parse.parse_qsl(fragment):
            out.append(("fragment", k, v))

    for h in entry.reqHeaders:
        name = (h.get("name") or "").lower()
        if name in TOKEN_HEADERS:
            # "Bearer xxx" / "Basic xxx" -> the credential itself
            out.append(("header", h.get("name") or "", (h.get("value") or "").split(" ")[-1]))

    for p in entry.postParams:
        out.append(("body", p["name"], p["value"]))

    return out


def token_candidates(entry: har.Entry) -> list[tuple[str, str, str, str]]:
    """Consumed values distinctive enough to trace back to a producer.

    Yields ``(location, name, decoded, raw)``. The decoded form is what gets
    matched against responses; the raw form is what literally appears in the
    request, which is what a replay script has to substitute.
    """
    seen: set[str] = set()
    out = []
    for location, name, value in consumed_values(entry):
        decoded = urllib.parse.unquote(value or "")[:MATCH_PREFIX]
        if not is_token_like(decoded) or decoded in seen:
            continue
        seen.add(decoded)
        out.append((location, name, decoded, value or ""))
    return out


class ResponseIndex:
    """Searchable view of what each response emitted."""

    def __init__(self, entries: list[har.Entry], raw_entries: list[dict]):
        self.bodies: list[str] = [har.body_text(r) for r in raw_entries]
        # A value embedded in an HTML attribute arrives &amp;-escaped; keep an
        # unescaped twin so it still matches.
        self.bodies_unescaped: list[str] = [
            html.unescape(b) if b and "&" in b else b for b in self.bodies
        ]
        self.header_blobs: list[str] = [
            " ".join(f"{h.get('name')}: {h.get('value')}" for h in e.respHeaders)
            for e in entries
        ]
        # (name, value) -> every index that set it, and name -> same, so a cookie
        # whose value was rotated still resolves to its most recent setter.
        self.cookie_setters: dict[tuple[str, str], list[int]] = collections.defaultdict(list)
        self.cookie_setters_by_name: dict[str, list[int]] = collections.defaultdict(list)
        for i, e in enumerate(entries):
            for c in e.respCookies:
                self.cookie_setters[(c["name"], c["value"])].append(i)
                self.cookie_setters_by_name[c["name"]].append(i)
            for raw_cookie in har.headers_all(e.respHeaders, "set-cookie"):
                pair = raw_cookie.split(";", 1)[0]
                if "=" in pair:
                    name, _, value = pair.partition("=")
                    name, value = name.strip(), value.strip()
                    if i not in self.cookie_setters[(name, value)]:
                        self.cookie_setters[(name, value)].append(i)
                    if i not in self.cookie_setters_by_name[name]:
                        self.cookie_setters_by_name[name].append(i)

        # Indexed on the normalized form so a trailing bare "?" cannot decide
        # whether two references to the same resource are seen as equal.
        self.by_url: dict[str, list[int]] = collections.defaultdict(list)
        for i, e in enumerate(entries):
            self.by_url[har.normalize_url(e.url)].append(i)

        # What each *request* sent, which is a different question from what a
        # response produced: it is how a value the client minted itself can be
        # traced at all. Only candidates distinctive enough to attribute are
        # indexed, by the same filter the token scan uses, so an ordinary
        # repeated parameter never links two requests together.
        self.sent_values: dict[str, list[int]] = collections.defaultdict(list)
        for i, e in enumerate(entries):
            for _, _, value, _ in token_candidates(e):
                if i not in self.sent_values[value]:
                    self.sent_values[value].append(i)

    def emitted(self, index: int, value: str) -> str | None:
        """Where response ``index`` emitted ``value`` -- a header, a body, or nowhere."""
        if value in self.header_blobs[index]:
            return "response header"
        body = self.bodies[index]
        if body and (value in body or value in self.bodies_unescaped[index]):
            return "response body"
        return None

    def latest_before(self, indices: list[int], before: int) -> int | None:
        """Most recent index in ``indices`` that precedes ``before``."""
        candidates = [i for i in indices if i < before]
        return max(candidates) if candidates else None

    def signals(self, entries: list[har.Entry]) -> dict:
        """Which provenance signals this capture actually supports.

        A HAR exported without response content, or from a browser that strips
        Referer, still analyses -- just with fewer edges. The UI warns instead of
        silently showing a thin graph.
        """
        textual = sum(
            1
            for i, e in enumerate(entries)
            if har.TEXTUAL_MIME.search(e.mimeType or "") and e.status
        )
        with_bodies = sum(1 for b in self.bodies if b)
        return {
            "entries": len(entries),
            "responseBodies": with_bodies,
            "textualResponses": textual,
            "bodiesMissing": textual > 0 and with_bodies < max(1, textual // 4),
            "withReferer": sum(1 for e in entries if har.header(e.reqHeaders, "referer")),
            "withInitiator": 0,
            "setCookies": len(self.cookie_setters),
        }
