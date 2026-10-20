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
from .provenance import ResponseIndex, token_candidates

#: Edge weights. Lower means a stronger claim that the dependency is mandatory.
WEIGHTS = {
    "redirect": 1,
    "token": 1,
    "cookie": 1,
    "initiator": 1,
    "form-post": 2,
    "cookie-name": 2,
    "referer": 4,
    "body-link": 5,
}

#: Kinds that mean "this request could not have succeeded without that one".
MANDATORY = {"redirect", "token", "cookie", "cookie-name", "form-post", "initiator"}

#: Preference when choosing the single most proximate cause of a request.
#: A cookie ranks low here on purpose: it is a *requirement*, not the trigger that
#: produced the request. It reappears in the required set instead.
SPINE_RANK = {
    "redirect": 0,
    "token": 1,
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
    "form-post": "form-submit",
    "initiator": "request",
    "referer": "navigation",
    "body-link": "navigation",
}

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
            self._edge_tokens(i, entry)
            self._edge_form_post(i, entry)
            self._edge_referer(i, entry)
            # Only as a fallback: if nothing else explains this request, look for
            # its URL in an earlier body (JS-driven requests with no Referer).
            if not self.parents.get(i):
                self._edge_body_link(i, entry)
        _ = idx

    def _edge_redirect(self, i: int, entry: har.Entry) -> None:
        for j in range(i - 1, max(-1, i - _REDIRECT_LOOKBACK), -1):
            target = self.entries[j].redirectURL
            if target and target == entry.url:
                self._add(i, j, "redirect", f"HTTP {self.entries[j].status} Location")
                return

    def _edge_initiator(self, i: int, raw: dict) -> None:
        # Chrome and Edge record what initiated each request. Firefox does not.
        initiator = (raw.get("_initiator") or {}).get("url")
        if not initiator:
            return
        j = self.index.latest_before(self.index.by_url.get(initiator, []), i)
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

    def _edge_tokens(self, i: int, entry: har.Entry) -> None:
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
                if resolved == entry.url:
                    self._add(i, j, "form-post", "<form action> in response body")
                    return

    def _edge_referer(self, i: int, entry: har.Entry) -> None:
        referer = har.header(entry.reqHeaders, "referer")
        if not referer:
            return
        indices = self.index.by_url.get(referer) or self.index.by_url.get(referer.rstrip("/")) or []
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

        path = [target]
        seen = {target}
        while len(path) <= _MAX_SPINE:
            current = path[-1]
            if len(path) > 1 and stop_rank is not None:
                seed = seed_by_index.get(current)
                if seed and seed.is_auth and seed.rank == stop_rank:
                    break
            best: tuple[tuple[int, int], int] | None = None
            for parent, edges in self.edges_of(current).items():
                if parent in seen:
                    continue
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

_CRED_PARAM = re.compile(
    r"(?:^|_|\b)(pass(?:word|wd)?|pwd|passe|motdepasse|secret|otp|totp|mfa_?code|"
    r"client_secret|credential)s?(?:$|_|\b)",
    re.I,
)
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
ROW_HEIGHT = 92


def layout(graph: DependencyGraph, nodes: set[int], spine: list[int]) -> dict[int, dict]:
    """Layered top-to-bottom placement: the spine runs down column 0.

    Layer is the longest path from a root within the induced subgraph, so an edge
    never points upwards and the spine reads as a straight descent.
    """
    ordered = sorted(nodes)
    induced = {
        n: [p for p in graph.edges_of(n) if p in nodes] for n in ordered
    }

    layer: dict[int, int] = {}
    for n in ordered:  # ascending index == topological order (parents precede children)
        parents = induced[n]
        layer[n] = max((layer[p] + 1 for p in parents), default=0)

    spine_rank = {n: k for k, n in enumerate(spine)}
    # Keep the spine on a single descending line even when siblings share a layer.
    by_layer: dict[int, list[int]] = collections.defaultdict(list)
    for n in ordered:
        by_layer[layer[n]].append(n)

    positions: dict[int, dict] = {}
    for layer_index, members in by_layer.items():
        members.sort(key=lambda n: (n not in spine_rank, n))
        for row, n in enumerate(members):
            positions[n] = {
                "layer": layer_index,
                "row": row,
                "x": row * COL_WIDTH,
                "y": layer_index * ROW_HEIGHT,
            }
    return positions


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

    positions = layout(graph, nodes, spine_path)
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

    return {
        "target": target,
        "spine": spine_path,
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
