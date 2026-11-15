"""Dependency graph construction, spine selection and layout.

Edges point from a request to the requests it depends on (child -> parent).
"""
from __future__ import annotations

import collections
import html
import re
import urllib.parse
from dataclasses import dataclass

from . import har
from .config import TOKEN_LOOKBACK
from .provenance import ResponseIndex, consumed_values, is_token_like, token_candidates

#: Edge weights. Lower means a stronger claim that the dependency is mandatory.
WEIGHTS = {
    "redirect": 1,
    "token": 1,
    "cookie": 1,
    "initiator": 1,
    "client-value": 1,
    "form-post": 2,
    "cookie-name": 2,
    "referer": 4,
    "body-link": 5,
}

#: Kinds that mean "this request could not have succeeded without that one".
MANDATORY = {
    "redirect",
    "token",
    "cookie",
    "cookie-name",
    "form-post",
    "initiator",
    "client-value",
}

#: Preference when choosing the single most proximate cause of a request.
#: A cookie ranks low here on purpose: it is a *requirement*, not the trigger that
#: produced the request. It reappears in the required set instead.
SPINE_RANK = {
    "redirect": 0,
    "token": 1,
    "client-value": 2,
    "form-post": 2,
    "initiator": 2,
    "referer": 3,
    "body-link": 4,
    "cookie": 5,
    "cookie-name": 6,
}

#: How each hop is labelled in the UI legend.
ROLE_BY_KIND = {
    "redirect": "redirect",
    "cookie": "cookie-grant",
    "cookie-name": "cookie-grant",
    "token": "token-exchange",
    "client-value": "client-state",
    "form-post": "form-submit",
    "initiator": "request",
    "referer": "navigation",
    "body-link": "navigation",
}

#: An identifier too short for the token scan: 2 to 9 characters, at least one
#: digit -- `843`, `A12`, `2024`. Words like `submit` or `true` are not ids.
_SHORT_ID = re.compile(r"(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{2,9}")


#: `name =`, `name:`, `"name":`, with an optional opening quote, ending right
#: where the value starts.
_ASSIGNED = re.compile(r"([A-Za-z_]\w*)[\"']?\s*[:=]\s*[\"']?$")
#: A short value can occur thousands of times in a minified script; the
#: assignment that names it is never that far in.
_MAX_OCCURRENCES = 500


def _related_names(a: str, b: str) -> bool:
    """Do two field names share a stem of at least four letters?

    `groupe` and `IdGroupe`, `groupId` and `CurrentGroupId`. Four letters is the
    shortest stem that is still a word rather than an accident.
    """
    a = re.sub(r"[^a-z]", "", a.lower())
    b = re.sub(r"[^a-z]", "", b.lower())
    if len(a) < 4 or len(b) < 4:
        return False
    for size in range(min(len(a), len(b)), 3, -1):
        if any(a[k : k + size] in b for k in range(len(a) - size + 1)):
            return True
    return False


_FORM_ACTION = re.compile(r"<form[^>]+action=[\"']?([^\"'>\s]+)", re.I)
_REDIRECT_LOOKBACK = 15
_MAX_SPINE = 400


@dataclass
class Edge:
    child: int
    parent: int
    kind: str
    weight: int
    why: str
    #: Machine-readable version of ``why``. Token edges carry the name, the
    #: value and where in the response it was found, which is what lets a replay
    #: script re-extract the value instead of hard-coding a stale one.
    meta: dict | None = None

    def as_dict(self) -> dict:
        return {
            "from": self.parent,
            "to": self.child,
            "kind": self.kind,
            "weight": self.weight,
            "why": self.why,
            "mandatory": self.kind in MANDATORY,
            "meta": self.meta,
        }


class DependencyGraph:
    def __init__(self, entries: list[har.Entry], raw_entries: list[dict]):
        self.entries = entries
        self.index = ResponseIndex(entries, raw_entries)
        # child -> parent -> [Edge]
        self.parents: dict[int, dict[int, list[Edge]]] = collections.defaultdict(
            lambda: collections.defaultdict(list)
        )
        self._build(raw_entries)
        self.seeds = detect_seeds(entries)
        self._reaching_auth: set[int] | None = None

    # ---------------------------------------------------------------- building

    def _add(
        self, child: int, parent: int | None, kind: str, why: str, meta: dict | None = None
    ) -> None:
        if parent is None or parent >= child:
            return
        bucket = self.parents[child][parent]
        if any(e.kind == kind and e.why == why for e in bucket):
            return
        bucket.append(Edge(child, parent, kind, WEIGHTS[kind], why, meta))

    def _build(self, raw_entries: list[dict]) -> None:
        idx = self.index
        for i, entry in enumerate(self.entries):
            self._edge_redirect(i, entry)
            self._edge_initiator(i, raw_entries[i])
            self._edge_cookies(i, entry)
            # Values no response produced are handed on to the next pass: either
            # they came from outside the capture, or the client minted them.
            self._edge_client_value(i, entry, self._edge_tokens(i, entry))
            self._edge_short_ids(i, entry)
            self._edge_form_post(i, entry)
            self._edge_referer(i, entry)
            # Only as a fallback: if nothing else explains this request, look for
            # its URL in an earlier body (JS-driven requests with no Referer).
            if not self.parents.get(i):
                self._edge_body_link(i, entry)
        _ = idx

    def _edge_redirect(self, i: int, entry: har.Entry) -> None:
        here = har.normalize_url(entry.url)
        for j in range(i - 1, max(-1, i - _REDIRECT_LOOKBACK), -1):
            target = self.entries[j].redirectURL
            if target and target == here:
                self._add(i, j, "redirect", f"HTTP {self.entries[j].status} Location")
                return

    def _edge_initiator(self, i: int, raw: dict) -> None:
        # Chrome and Edge record what initiated each request. Firefox does not.
        initiator = (raw.get("_initiator") or {}).get("url")
        if not initiator:
            return
        j = self.index.latest_before(
            self.index.by_url.get(har.normalize_url(initiator), []), i
        )
        if j is not None:
            self._add(i, j, "initiator", f"initiated by {initiator[:80]}")

    def _edge_cookies(self, i: int, entry: har.Entry) -> None:
        for cookie in entry.reqCookies:
            name, value = cookie["name"], cookie["value"]
            j = self.index.latest_before(self.index.cookie_setters.get((name, value), []), i)
            if j is not None:
                self._add(i, j, "cookie", f"Set-Cookie {name}", {"cookie": name, "value": value})
                continue
            # Same cookie, different value: the server rotated it.
            j = self.index.latest_before(self.index.cookie_setters_by_name.get(name, []), i)
            if j is not None:
                self._add(i, j, "cookie-name", f"cookie {name} (value since rotated)")

    def _edge_tokens(self, i: int, entry: har.Entry) -> list[tuple[str, str, str, str]]:
        """Values traced to the response that produced them.

        Returns the candidates no response accounts for, for the next pass.
        """
        unexplained = []
        for location, name, value, raw in token_candidates(entry):
            # Nearest earlier producer, not the earliest: the value was handed to
            # you by the response just before, not by a page 200 requests back.
            for j in range(i - 1, max(-1, i - TOKEN_LOOKBACK - 1), -1):
                where = self.index.emitted(j, value)
                if where:
                    self._add(
                        i,
                        j,
                        "token",
                        f'{location} "{name}" from {where}',
                        {
                            "location": location,
                            "name": name,
                            "value": value,
                            "raw": raw,
                            "source": "header" if where == "response header" else "body",
                        },
                    )
                    break
            else:
                unexplained.append((location, name, value, raw))
        return unexplained

    def _edge_client_value(
        self, i: int, entry: har.Entry, unexplained: list[tuple[str, str, str, str]]
    ) -> None:
        """A distinctive value this request shares with an earlier one, that no
        response ever produced.

        Something had to mint it, and if no response did then the page did: a
        client-side session identifier, an idempotency key, a PKCE verifier, a
        correlation id. The requests that share it are not independent -- the
        later one only means anything because the earlier one established the
        value -- so this is as mandatory as a token handed over by the server,
        and a replay has to send one value to both.

        Without this a whole class of modern application has no visible
        dependencies at all. A page that signs in, encrypts the result under an
        id it generated, stores it and reads it back shows up as a set of
        unrelated requests, because every link between them went through the
        browser's memory rather than over HTTP.
        """
        for location, name, value, raw in unexplained:
            # A credential is not a correlation id. The human supplied it, the
            # page did not mint it, and two sign-ins sharing a password says
            # nothing about one depending on the other. Letting these through
            # also had a nastier consequence: downstream, a minted value is
            # emitted with the captured value as its default, which would put a
            # real password back into the generated script.
            if CREDENTIAL_PARAM.search(name or "") or IDENTITY_PARAM.search(name or ""):
                continue
            j = self.index.latest_before(self.index.sent_values.get(value, []), i)
            if j is None:
                continue
            self._add(
                i,
                j,
                "client-value",
                f'{location} "{name}" was minted by the page and first sent by #{j}',
                {
                    "location": location,
                    "name": name,
                    "value": value,
                    "raw": raw,
                    "source": "client",
                },
            )

    def _edge_short_ids(self, i: int, entry: har.Entry) -> None:
        """A short identifier, traced to the response that named it.

        An account number or a group -- `groupe=843` -- is far too short to trace
        by value: "843" turns up in a hundred responses by coincidence, which is
        why the token scan ignores anything that short. But it matters as much as
        any token. It belongs to one account, and a replay that sends the captured
        one asks for someone else's data.

        So it is traced by name instead: the nearest earlier response that
        *assigns* exactly this value to a name sharing a stem with the parameter's
        own -- `var IdGroupe = 843;` for `groupe`, `CurrentGroupId='843'` for
        `groupId`. A value merely appearing is not enough; a value given a related
        name is a statement about what it is.
        """
        for location, name, value in consumed_values(entry):
            if (
                location not in ("query", "body")
                or not _SHORT_ID.fullmatch(value or "")
                or is_token_like(value)
                or CREDENTIAL_PARAM.search(name or "")
                or IDENTITY_PARAM.search(name or "")
            ):
                continue
            for j in range(i - 1, max(-1, i - TOKEN_LOOKBACK - 1), -1):
                source = self._named_assignment(j, name, value)
                if source:
                    self._add(
                        i,
                        j,
                        "token",
                        f'{location} "{name}" from response body, where it is named "{source}"',
                        {
                            "location": location,
                            "name": name,
                            "value": value,
                            "raw": value,
                            "source": "body",
                            "source_name": source,
                        },
                    )
                    break

    def _named_assignment(self, j: int, name: str, value: str) -> str | None:
        """The name response ``j`` gives ``value``, if it is related to ``name``.

        Jumps from one occurrence of the value to the next and looks only at the
        few characters in front of each. A regex scanning the whole body for
        `name = value` would try a match at every position of every multi-megabyte
        script in the capture, for every short id in every request: on a real
        482-request capture that took analysis from under two seconds to fifty.
        """
        body = self.index.bodies_unescaped[j]
        if not body:
            return None
        start, seen = 0, 0
        while seen < _MAX_OCCURRENCES:
            at = body.find(value, start)
            if at < 0:
                return None
            start, seen = at + 1, seen + 1
            follows = body[at + len(value) : at + len(value) + 1]
            if follows and (follows.isalnum() or follows in "_."):
                continue  # "843" inside "8431"
            match = _ASSIGNED.search(body, max(0, at - 64), at)
            if match and _related_names(match.group(1), name):
                return match.group(1)
        return None

    def _edge_form_post(self, i: int, entry: har.Entry) -> None:
        if entry.method != "POST":
            return
        for j in range(i - 1, max(-1, i - TOKEN_LOOKBACK - 1), -1):
            body = self.index.bodies_unescaped[j]
            if not body or "<form" not in body.lower():
                continue
            base = self.entries[j].url
            for match in _FORM_ACTION.finditer(body):
                action = html.unescape(match.group(1))
                try:
                    resolved = urllib.parse.urljoin(base, action)
                except Exception:
                    continue
                if har.normalize_url(resolved) == har.normalize_url(entry.url):
                    self._add(i, j, "form-post", "<form action> in response body")
                    return

    def _edge_referer(self, i: int, entry: har.Entry) -> None:
        referer = har.header(entry.reqHeaders, "referer")
        if not referer:
            return
        key = har.normalize_url(referer)
        indices = self.index.by_url.get(key) or self.index.by_url.get(key.rstrip("/")) or []
        j = self.index.latest_before(indices, i)
        if j is not None:
            self._add(i, j, "referer", f"Referer: {referer[:100]}")

    def _edge_body_link(self, i: int, entry: har.Entry) -> None:
        split = urllib.parse.urlsplit(entry.url)
        key = split.path + (f"?{split.query}" if split.query else "")
        if len(key) <= 6:
            return
        for j in range(i - 1, max(-1, i - TOKEN_LOOKBACK - 1), -1):
            body = self.index.bodies_unescaped[j]
            if body and key in body:
                self._add(i, j, "body-link", "URL appears in response body")
                return

    # ----------------------------------------------------------------- queries

    def edges_of(self, child: int) -> dict[int, list[Edge]]:
        return self.parents.get(child, {})

    def nodes_reaching_auth(self) -> set[int]:
        """Nodes from which a sign-in can still be reached by following parents.

        Walking only the strongest edge at each fork loses the login whenever a
        slightly weaker edge was the one explaining it -- a redirect usually
        outranks the token edge that carries a ticket back to the credential
        POST, and the redirect's branch can dead-end at the first page load.
        Knowing which branches still lead to a sign-in lets the walk prefer them.
        """
        if self._reaching_auth is not None:
            return self._reaching_auth

        wanted = {seed.index for seed in self.seeds if seed.is_auth}
        children: dict[int, set[int]] = collections.defaultdict(set)
        for child, parents in self.parents.items():
            for parent in parents:
                children[parent].add(child)

        reached = set(wanted)
        stack = list(wanted)
        while stack:
            for child in children.get(stack.pop(), ()):
                if child not in reached:
                    reached.add(child)
                    stack.append(child)
        self._reaching_auth = reached
        return reached

    def ancestors(self, target: int) -> set[int]:
        """Every request the target transitively depends on."""
        seen = {target}
        stack = [target]
        while stack:
            for parent in self.edges_of(stack.pop()):
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        return seen

    def required_set(self, nodes: list[int]) -> set[int]:
        """Closure over mandatory edges: what you would actually have to replay."""
        need = set(nodes)
        stack = list(nodes)
        while stack:
            for parent, edges in self.edges_of(stack.pop()).items():
                if parent not in need and any(e.kind in MANDATORY for e in edges):
                    need.add(parent)
                    stack.append(parent)
        return need

    def spine(self, target: int) -> tuple[list[int], str]:
        """The chain of proximate causes from an auth seed down to the target.

        Deliberately NOT a shortest path. A long-lived session cookie creates a
        weight-1 edge from an early request straight to a late one, so Dijkstra
        hops over the entire auth flow -- on a real capture that collapsed a
        13-hop SSO chain to 2 hops. Walking the strongest *proximate* cause
        instead yields the chain you actually need.
        """
        seed_by_index = {s.index: s for s in self.seeds}
        ancestors = self.ancestors(target)

        # Stop at the strongest seed kind that is actually reachable, not at the
        # first seed met: an OAuth spine must not halt at the token exchange when
        # the credential POST that produced its code is further upstream.
        reachable_ranks = [
            seed_by_index[i].rank
            for i in ancestors
            if i != target and i in seed_by_index and seed_by_index[i].is_auth
        ]
        stop_rank = min(reachable_ranks) if reachable_ranks else None

        anchored = self.nodes_reaching_auth()

        path = [target]
        seen = {target}
        while len(path) <= _MAX_SPINE:
            current = path[-1]
            if len(path) > 1 and stop_rank is not None:
                seed = seed_by_index.get(current)
                if seed and seed.is_auth and seed.rank == stop_rank:
                    break

            options = [
                (parent, edges)
                for parent, edges in self.edges_of(current).items()
                if parent not in seen
            ]
            # A branch that still leads to a sign-in explains more than a
            # nominally stronger edge that dead-ends at the first page load, so
            # it wins outright; rank only decides between equals.
            towards_login = [item for item in options if item[0] in anchored]
            pool = towards_login or options

            best: tuple[tuple[int, int], int] | None = None
            for parent, edges in pool:
                # strongest kind first, then nearest in time
                key = (min(SPINE_RANK[e.kind] for e in edges), -parent)
                if best is None or key < best[0]:
                    best = (key, parent)
            if best is None:
                break
            path.append(best[1])
            seen.add(best[1])

        path.reverse()
        root_seed = seed_by_index.get(path[0])
        return path, (root_seed.label if root_seed else "earliest known cause")

    def primary_edge(self, child: int, parent: int) -> Edge | None:
        edges = self.edges_of(child).get(parent) or []
        return min(edges, key=lambda e: (SPINE_RANK[e.kind], e.weight)) if edges else None


# ---------------------------------------------------------------------- seeds

#: Fields that carry a secret. Also used by the replay script, which refuses to
#: bake these into a file you might share.
CREDENTIAL_PARAM = re.compile(
    r"(?:^|_|\b)(pass(?:word|wd)?|pwd|passe|motdepasse|secret|otp|totp|mfa_?code|"
    r"client_secret|credential)s?(?:$|_|\b)",
    re.I,
)

#: Fields that name the account. Not secret, but browsers scrub them on export
#: too, so the captured value is a placeholder rather than anything usable.
IDENTITY_PARAM = re.compile(
    r"(?:^|_|\b)(user(?:name|id)?|login|logon|uid|e?mail|account|identifiant)s?(?:$|_|\b)",
    re.I,
)

_CRED_PARAM = CREDENTIAL_PARAM
_SEED_KINDS = (
    (0, "credentials", "credentials submitted"),
    (1, "tokenGrant", "OAuth token exchange"),
    (2, "basicAuth", "HTTP Basic auth"),
    (3, "navigation", "document navigation"),
)


@dataclass
class Seed:
    index: int
    rank: int
    kind: str
    label: str

    @property
    def is_auth(self) -> bool:
        return self.rank <= 2

    def as_dict(self) -> dict:
        return {"index": self.index, "kind": self.kind, "label": self.label, "rank": self.rank}


def detect_seeds(entries: list[har.Entry]) -> list[Seed]:
    """Requests that plausibly start an authenticated workflow, strongest first."""
    seeds: list[Seed] = []
    for i, entry in enumerate(entries):
        names = [p["name"] for p in entry.postParams] + [q["name"] for q in entry.query]
        authorization = (har.header(entry.reqHeaders, "authorization") or "").lower()

        if any(_CRED_PARAM.search(n or "") for n in names):
            rank = 0
        elif "grant_type" in names or "code_verifier" in names or "client_assertion" in names:
            rank = 1
        elif authorization.startswith("basic "):
            rank = 2
        elif entry.resourceType == "document" and entry.method == "GET":
            rank = 3
        else:
            continue
        _, kind, label = _SEED_KINDS[rank]
        seeds.append(Seed(index=i, rank=rank, kind=kind, label=label))
    return seeds


# --------------------------------------------------------------------- layout

COL_WIDTH = 300
NODE_HEIGHT = 66
NODE_WIDTH = 268
#: Height of one edge label, and the breathing room around a band of them.
LABEL_HEIGHT = 18
BAND_PADDING = 8
#: Minimum vertical gap between two rows of nodes, even with no labels at all.
MIN_GAP = 26


def _label_text(edges: list[Edge]) -> str:
    """The strongest reason, plus a count of the others."""
    strongest = min(edges, key=lambda e: (SPINE_RANK[e.kind], e.weight))
    extra = len(edges) - 1
    return f"{strongest.kind} +{extra}" if extra else strongest.kind


def _label_width(text: str) -> float:
    # 9.5px monospace plus padding and border; see .edge-chip in styles.css.
    return len(text) * 5.6 + 14


def layout(graph: "DependencyGraph", nodes: set[int], spine: list[int]) -> tuple[dict, list[dict]]:
    """Place the nodes and their edge labels together.

    Labels used to be positioned in the browser, which could only nudge them
    around a layout that had already been fixed -- and in a single-column chain
    there is nowhere to nudge to, so they ended up drawn over the node cards.
    Sizing each row gap to fit the labels that belong in it removes the conflict
    instead of trying to resolve it afterwards.
    """
    ordered = sorted(nodes)
    induced = {n: [p for p in graph.edges_of(n) if p in nodes] for n in ordered}

    layer: dict[int, int] = {}
    for n in ordered:  # ascending index is a topological order
        layer[n] = max((layer[p] + 1 for p in induced[n]), default=0)

    spine_rank = {n: k for k, n in enumerate(spine)}
    by_layer: dict[int, list[int]] = collections.defaultdict(list)
    for n in ordered:
        by_layer[layer[n]].append(n)
    for members in by_layer.values():
        members.sort(key=lambda n: (n not in spine_rank, n))

    column: dict[int, int] = {}
    for members in by_layer.values():
        for row, n in enumerate(members):
            column[n] = row

    # Every label belongs to the band just below its source node, so which band
    # it lands in never depends on where the rows end up.
    grouped: dict[tuple[int, int], list[Edge]] = collections.defaultdict(list)
    for child in ordered:
        for parent, edges in graph.edges_of(child).items():
            if parent in nodes:
                grouped[(parent, child)].extend(edges)

    bands: dict[int, list[dict]] = collections.defaultdict(list)
    for (parent, child), edges in grouped.items():
        text = _label_text(edges)
        source_x = column[parent] * COL_WIDTH + NODE_WIDTH / 2
        target_x = column[child] * COL_WIDTH + NODE_WIDTH / 2
        bands[layer[parent]].append(
            {
                "key": f"{parent}->{child}",
                "from": parent,
                "to": child,
                "text": text,
                # Pull long edges slightly towards their target so the label
                # still reads as belonging to that line.
                "x": source_x + (target_x - source_x) * 0.15,
                "width": _label_width(text),
            }
        )

    # Within a band, labels share a row whenever they are far enough apart
    # horizontally; otherwise they take the next row down. The band is then tall
    # enough for however many rows that needed.
    rows_per_band: dict[int, int] = {}
    for band, labels in bands.items():
        labels.sort(key=lambda item: item["x"])
        placed: list[list[dict]] = []
        for label in labels:
            for row, occupants in enumerate(placed):
                clash = any(
                    abs(other["x"] - label["x"]) < (other["width"] + label["width"]) / 2 + 8
                    for other in occupants
                )
                if not clash:
                    occupants.append(label)
                    label["row"] = row
                    break
            else:
                label["row"] = len(placed)
                placed.append([label])
        rows_per_band[band] = max(len(placed), 1)

    # Walk down the layers, giving each gap exactly the height its labels need.
    top: dict[int, float] = {}
    y = 0.0
    for index in range(max(by_layer) + 1 if by_layer else 1):
        top[index] = y
        needed = rows_per_band.get(index, 0) * LABEL_HEIGHT + 2 * BAND_PADDING
        y += NODE_HEIGHT + max(MIN_GAP, needed)

    positions = {
        n: {
            "layer": layer[n],
            "row": column[n],
            "x": column[n] * COL_WIDTH,
            "y": top[layer[n]],
        }
        for n in ordered
    }

    label_payload = []
    for band, labels in bands.items():
        band_top = top[band] + NODE_HEIGHT
        for label in labels:
            label_payload.append(
                {
                    "key": label["key"],
                    "from": label["from"],
                    "to": label["to"],
                    "text": label["text"],
                    "x": label["x"],
                    "y": band_top + BAND_PADDING + label["row"] * LABEL_HEIGHT + LABEL_HEIGHT / 2,
                }
            )
    return positions, label_payload


def build_view(graph: DependencyGraph, target: int, mandatory_only: bool = False,
               include_static: bool = True) -> dict:
    """Everything the UI needs to draw the tree for one selected request."""
    spine_path, root_label = graph.spine(target)
    required = graph.required_set(spine_path)
    ancestors = graph.ancestors(target)

    nodes = set(ancestors)
    if mandatory_only:
        nodes = set(required)
    if not include_static:
        static = {"image", "style", "font", "media"}
        nodes = {
            n for n in nodes
            if n in required or n == target or graph.entries[n].resourceType not in static
        }

    positions, labels = layout(graph, nodes, spine_path)
    spine_set = set(spine_path)

    node_payload = []
    for n in sorted(nodes):
        entry = graph.entries[n]
        pos = positions[n]
        node_payload.append(
            {
                "id": n,
                **pos,
                "method": entry.method,
                "url": entry.url,
                "host": entry.host,
                "path": entry.path,
                "status": entry.status,
                "resourceType": entry.resourceType,
                "aborted": entry.aborted,
                "offsetMs": entry.offsetMs,
                "onSpine": n in spine_set,
                "required": n in required,
                "isTarget": n == target,
                "spineIndex": spine_path.index(n) if n in spine_set else None,
            }
        )

    edge_payload = []
    for child in sorted(nodes):
        for parent, edges in graph.edges_of(child).items():
            if parent not in nodes:
                continue
            for edge in edges:
                if mandatory_only and edge.kind not in MANDATORY:
                    continue
                payload = edge.as_dict()
                payload["onSpine"] = (
                    child in spine_set
                    and parent in spine_set
                    and abs(spine_path.index(child) - spine_path.index(parent)) == 1
                )
                edge_payload.append(payload)

    steps = []
    for position, node in enumerate(spine_path):
        entry = graph.entries[node]
        nxt = spine_path[position + 1] if position + 1 < len(spine_path) else None
        reasons = []
        role = "target" if node == target else "request"
        if nxt is not None:
            for edge in sorted(
                graph.edges_of(nxt).get(node, []), key=lambda e: SPINE_RANK[e.kind]
            ):
                reasons.append({"kind": edge.kind, "why": edge.why})
            if reasons:
                role = ROLE_BY_KIND.get(reasons[0]["kind"], "request")
        if position == 0:
            seed = next((s for s in graph.seeds if s.index == node), None)
            if seed and seed.is_auth:
                role = seed.kind
        steps.append(
            {
                "position": position,
                "id": node,
                "method": entry.method,
                "url": entry.url,
                "host": entry.host,
                "path": entry.path,
                "status": entry.status,
                "aborted": entry.aborted,
                "role": role,
                "leadsTo": nxt,
                "reasons": reasons,
            }
        )

    # Decorate the labels the layout produced with the styling the UI needs.
    edge_by_key = {}
    for edge in edge_payload:
        edge_by_key.setdefault(f"{edge['from']}->{edge['to']}", []).append(edge)
    label_payload = []
    for label in labels:
        group = edge_by_key.get(label["key"])
        if not group:
            continue
        strongest = min(group, key=lambda e: (SPINE_RANK[e["kind"]], e["weight"]))
        label_payload.append(
            {
                **label,
                "kind": strongest["kind"],
                "mandatory": strongest["mandatory"],
                "onSpine": any(e["onSpine"] for e in group),
                "why": "\n".join(f"{e['kind']}: {e['why']}" for e in group),
            }
        )

    root_seed = next((s for s in graph.seeds if s.index == spine_path[0]), None)

    return {
        "target": target,
        "spine": spine_path,
        # Whether the chain actually starts at a sign-in. When it does not, the
        # capture began from an already-authenticated session and no replay of
        # it can authenticate itself.
        "startsAtLogin": bool(root_seed and root_seed.is_auth),
        "labels": label_payload,
        "rootLabel": root_label,
        "steps": steps,
        "requiredSet": sorted(required),
        "ancestors": sorted(ancestors),
        "nodes": node_payload,
        "edges": edge_payload,
        "seeds": [s.as_dict() for s in graph.seeds if s.is_auth][:20],
        "stats": {
            "ancestors": len(ancestors),
            "required": len(required),
            "spineLength": len(spine_path),
            "shown": len(nodes),
        },
    }
