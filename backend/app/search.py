"""Field-aware filtering of a capture.

The bare query filters on the request URL, which is what you want most of the
time. Anything more specific is reached with a ``field:value`` prefix, so you can
chase a cookie value or a form field name across hundreds of requests:

    cookie-value:ST-414          requests that carry that ticket
    body-field:SAMLResponse      requests posting a SAML assertion
    set-cookie:session           responses that mint a session cookie
    -host:cdn.example.com        everything except the CDN

Terms are ANDed, matching is case-insensitive substring, and a leading ``-``
negates a term. Values containing spaces can be quoted.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

from . import har

#: field -> human description, shown in the UI's help popover.
FIELDS: dict[str, str] = {
    "url": "full request URL (the default)",
    "host": "request host",
    "path": "request path",
    "method": "GET, POST, …",
    "status": "response status; 404, or 3xx for a whole class",
    "type": "document, script, xhr, image, style, font, media",
    "mime": "response content type",
    "cookie": "name or value of a cookie the request sends",
    "cookie-name": "name of a cookie the request sends",
    "cookie-value": "value of a cookie the request sends",
    "set-cookie": "name or value of a cookie the response sets",
    "header": "name or value of a request header",
    "header-name": "name of a request header",
    "header-value": "value of a request header",
    "resp-header": "name or value of a response header",
    "query": "name or value of a query-string parameter",
    "query-name": "name of a query-string parameter",
    "query-value": "value of a query-string parameter",
    "body": "anything in the request body",
    "body-field": "name of a request body field",
    "body-value": "value of a request body field",
    "response-body": "anything in the response body",
    "text": "any of the above at once",
}

_STATUS_CLASS = re.compile(r"^([1-5])xx$", re.I)


class SearchError(ValueError):
    pass


@dataclass
class Term:
    field: str
    value: str
    negated: bool = False

    def as_dict(self) -> dict:
        return {"field": self.field, "value": self.value, "negated": self.negated}


def parse(query: str) -> list[Term]:
    """Split a query string into terms. Unknown fields raise SearchError."""
    try:
        tokens = shlex.split(query)
    except ValueError:
        # An unbalanced quote while the user is still typing: fall back to
        # whitespace splitting rather than erroring on every keystroke.
        tokens = query.split()

    terms: list[Term] = []
    for token in tokens:
        negated = token.startswith("-") and len(token) > 1
        if negated:
            token = token[1:]
        field, separator, value = token.partition(":")
        if separator and field.lower() in FIELDS:
            if value:
                terms.append(Term(field.lower(), value.lower(), negated))
        elif separator and field.lower() not in FIELDS and "://" not in token:
            raise SearchError(
                f"unknown field {field!r}. Try one of: {', '.join(sorted(FIELDS))}"
            )
        else:
            terms.append(Term("url", token.lower(), negated))
    return terms


def _pairs(items: list[dict], key: str = "name", value: str = "value") -> list[str]:
    return [f"{item.get(key, '')} {item.get(value, '')}" for item in items]


class EntryIndex:
    """Haystacks for one entry, built once per search.

    Keeps both the original text (for snippets the user can read) and a
    lower-cased copy (for matching).
    """

    __slots__ = ("fields", "original", "everything")

    def __init__(self, entry: har.Entry, response_body: str):
        set_cookie = har.headers_all(entry.respHeaders, "set-cookie")
        body_fields = [p["name"] for p in entry.postParams]
        body_values = [p["value"] for p in entry.postParams]

        self.fields: dict[str, str] = {
            "url": entry.url,
            "host": entry.host,
            "path": entry.path,
            "method": entry.method,
            "status": str(entry.status),
            "type": entry.resourceType,
            "mime": entry.mimeType,
            "cookie-name": "\n".join(c["name"] for c in entry.reqCookies),
            "cookie-value": "\n".join(c["value"] for c in entry.reqCookies),
            "set-cookie": "\n".join(set_cookie),
            "header-name": "\n".join(h.get("name", "") for h in entry.reqHeaders),
            "header-value": "\n".join(h.get("value", "") for h in entry.reqHeaders),
            "resp-header": "\n".join(_pairs(entry.respHeaders)),
            "query-name": "\n".join(q["name"] for q in entry.query),
            "query-value": "\n".join(q["value"] for q in entry.query),
            "body-field": "\n".join(body_fields),
            "body-value": "\n".join(body_values),
            "response-body": response_body,
        }
        self.fields["cookie"] = (
            self.fields["cookie-name"] + "\n" + self.fields["cookie-value"]
        )
        self.fields["header"] = (
            self.fields["header-name"] + "\n" + self.fields["header-value"]
        )
        self.fields["query"] = self.fields["query-name"] + "\n" + self.fields["query-value"]
        self.fields["body"] = "\n".join(
            [self.fields["body-field"], self.fields["body-value"], entry.postTextPreview or ""]
        )
        self.original = dict(self.fields)
        for key, value in self.fields.items():
            self.fields[key] = value.lower()
        self.everything = "\n".join(self.fields.values())

    def matches(self, term: Term) -> bool:
        if term.field == "status":
            hit = _status_matches(self.fields["status"], term.value)
        elif term.field == "text":
            hit = term.value in self.everything
        else:
            hit = term.value in self.fields.get(term.field, "")
        return not hit if term.negated else hit

    def locate(self, term: Term, limit: int = 3) -> list[dict]:
        """Where this term matched, with a readable snippet around each hit.

        A row can match on something the timeline never shows -- a cookie value,
        a field buried in a response body -- so the UI has to be able to say why
        a request is in the list.
        """
        if term.negated or term.field == "status":
            return []
        fields = (
            [f for f in self.original if f not in ("cookie", "header", "query", "body", "text")]
            if term.field == "text"
            else [term.field]
        )
        found: list[dict] = []
        for field in fields:
            haystack = self.fields.get(field, "")
            at = haystack.find(term.value)
            if at == -1:
                continue
            text = self.original.get(field, "")
            start = max(0, at - 36)
            end = min(len(text), at + len(term.value) + 36)
            found.append(
                {
                    "field": field,
                    "snippet": ("…" if start else "") + text[start:end] + ("…" if end < len(text) else ""),
                    "match": text[at : at + len(term.value)],
                }
            )
            if len(found) >= limit:
                break
        return found


def _status_matches(status: str, wanted: str) -> bool:
    klass = _STATUS_CLASS.match(wanted)
    if klass:
        return status.startswith(klass.group(1)) and len(status) == 3
    return wanted in status


def search(
    entries: list[har.Entry], bodies: list[str], query: str
) -> tuple[list[int], list[Term], dict[int, list[dict]]]:
    """Entry ids matching every term, the parsed terms, and where each matched."""
    terms = parse(query)
    if not terms:
        return [entry.id for entry in entries], terms, {}

    # Only build the haystacks a query actually needs; response bodies are the
    # expensive one and most queries never touch them.
    wants_body = any(t.field in ("response-body", "text") for t in terms)

    matched: list[int] = []
    where: dict[int, list[dict]] = {}
    for entry in entries:
        body = bodies[entry.id] if wants_body else ""
        index = EntryIndex(entry, body)
        if not all(index.matches(term) for term in terms):
            continue
        matched.append(entry.id)
        hits: list[dict] = []
        for term in terms:
            hits.extend(index.locate(term))
        if hits:
            where[entry.id] = hits[:4]
    return matched, terms, where
