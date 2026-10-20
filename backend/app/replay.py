"""Export a dependency chain as a runnable curl script, or as a .har.

The curl script is meant to actually run. Every value whose producer is also in
the chain is re-extracted from that step's live response and passed on in a shell
variable, so a ticket, a CSRF token or a session identifier is whatever the
server just issued rather than the stale one from the capture. Values whose
producer is outside the chain are left as captured, with a comment saying which
request minted them.
"""
from __future__ import annotations

import re
import shlex

from .graph import DependencyGraph

#: Headers worth replaying. Hop-by-hop and fingerprinting headers are noise.
_KEEP = {
    "content-type",
    "authorization",
    "accept",
    "origin",
    "referer",
    "x-csrf-token",
    "x-xsrf-token",
    "x-requested-with",
    "x-api-key",
    "soapaction",
}

#: Values shorter than this are too generic to substitute safely -- replacing a
#: three-character string everywhere it appears would corrupt unrelated text.
_MIN_SUBSTITUTION = 8

_SHELL_UNSAFE = re.compile(r'(["\\`$])')


def _var_name(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper() or "VALUE"
    if base[0].isdigit():
        base = f"V_{base}"
    candidate, suffix = base, 2
    while candidate in taken:
        candidate = f"{base}_{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate


class _Bindings:
    """Which captured values become shell variables, and where they come from."""

    def __init__(self, graph: DependencyGraph, spine: list[int]):
        self.position = {node: index for index, node in enumerate(spine)}
        # literal text -> variable name, for substitution into later steps
        self.substitutions: dict[str, str] = {}
        # step index -> [(variable, name, source, fallback)] to extract after it
        self.extractions: dict[int, list[tuple[str, str, str, str]]] = {}
        # step index -> [comment] for values this chain cannot produce
        self.external: dict[int, list[str]] = {}

        taken: set[str] = set()
        seen_values: set[str] = set()

        for node in spine:
            step = self.position[node]
            for parent, edges in sorted(graph.edges_of(node).items()):
                for edge in edges:
                    if edge.kind != "token" or not edge.meta:
                        continue
                    value = edge.meta.get("value") or ""
                    raw = edge.meta.get("raw") or ""
                    name = edge.meta.get("name") or "value"
                    if len(value) < _MIN_SUBSTITUTION or value in seen_values:
                        continue

                    if parent not in self.position:
                        # Produced outside the chain: nothing to extract from.
                        self.external.setdefault(step, []).append(
                            f'"{name}" came from request #{parent}, which is not in this '
                            f"chain -- left as captured"
                        )
                        continue

                    seen_values.add(value)
                    variable = _var_name(name, taken)
                    self.extractions.setdefault(self.position[parent], []).append(
                        (variable, name, edge.meta.get("source") or "body", value)
                    )
                    # Both forms: the decoded value is what matched the response,
                    # the raw form is what literally appears in the request.
                    for literal in (raw, value):
                        if len(literal) >= _MIN_SUBSTITUTION:
                            self.substitutions[literal] = variable

    def interpolate(self, text: str) -> str:
        """A shell literal for ``text`` with known values swapped for variables."""
        if not text:
            return "''"
        literals = sorted(self.substitutions, key=len, reverse=True)
        pieces: list[tuple[str, bool]] = []  # (text, is_variable)
        rest = text
        while rest:
            hit, where = None, len(rest)
            for literal in literals:
                index = rest.find(literal)
                if index != -1 and index < where:
                    hit, where = literal, index
            if hit is None:
                pieces.append((rest, False))
                break
            if where:
                pieces.append((rest[:where], False))
            pieces.append((self.substitutions[hit], True))
            rest = rest[where + len(hit) :]

        if not any(is_var for _, is_var in pieces):
            return shlex.quote(text)
        # A variable has to expand, so this becomes a double-quoted string and
        # every other shell metacharacter in it must be escaped by hand.
        body = "".join(
            f"${{{chunk}}}" if is_var else _SHELL_UNSAFE.sub(r"\\\1", chunk)
            for chunk, is_var in pieces
        )
        return f'"{body}"'


_GRAB = r'''
# Pull a value out of a saved response. Tries the three shapes these values
# actually take: a query parameter on a redirect, an HTML form field, and a JSON
# property. Falls back to the value from the capture, which is almost certainly
# stale -- the warning names the step to go and look at.
grab() {
  local prefix="$1" name="$2" fallback="$3" value=""
  for file in "${prefix}.headers" "${prefix}.body"; do
    [ -s "$file" ] || continue
    value=$(sed -n "s/.*[?&]${name}=\([^&\"'[:space:]]*\).*/\1/p" "$file" 2>/dev/null | head -1 || true)
    [ -n "$value" ] || value=$(sed -n "s/.*name=[\"']${name}[\"'][^>]*value=[\"']\([^\"']*\)[\"'].*/\1/p" "$file" 2>/dev/null | head -1 || true)
    [ -n "$value" ] || value=$(sed -n "s/.*[\"']${name}[\"'][[:space:]]*:[[:space:]]*[\"']\([^\"']*\)[\"'].*/\1/p" "$file" 2>/dev/null | head -1 || true)
    if [ -n "$value" ]; then break; fi
  done
  if [ -z "$value" ]; then
    printf 'warning: could not re-extract %s from %s; using the captured value\n' \
      "$name" "$prefix" >&2
    value="$fallback"
  fi
  printf '%s' "$value"
}
'''


def _flags(entry, bindings: _Bindings, step: int) -> list[str]:
    """curl flags for one request, one per list item."""
    flags = [
        "-sS",
        f'-D "$WORK/step{step:02d}.headers"',
        f'-o "$WORK/step{step:02d}.body"',
        '-b "$JAR"',
        '-c "$JAR"',
        f"-X {entry.method}",
    ]

    for header in entry.reqHeaders:
        if (header.get("name") or "").lower() not in _KEEP:
            continue
        pair = f"{header['name']}: {header.get('value', '')}"
        flags.append(f"-H {bindings.interpolate(pair)}")

    if entry.postParams and "urlencoded" in (entry.postMime or ""):
        for param in entry.postParams:
            pair = f"{param['name']}={param['value']}"
            flags.append(f"--data-urlencode {bindings.interpolate(pair)}")
    elif entry.postTextPreview:
        flags.append(f"--data-raw {bindings.interpolate(entry.postTextPreview)}")

    flags.append(bindings.interpolate(entry.url))
    return flags


def as_curl_script(graph: DependencyGraph, spine: list[int], target: int) -> str:
    bindings = _Bindings(graph, spine)
    dynamic = sum(len(v) for v in bindings.extractions.values())

    lines = [
        "#!/usr/bin/env bash",
        "# Generated by request-tree: the mandatory chain leading to",
        f"#   {graph.entries[target].url}",
        "#",
        "# Replay order matters: each step depends on cookies or tokens produced by",
        "# the one before it. Cookies are carried automatically in a shared jar.",
    ]
    if dynamic:
        lines += [
            f"# {dynamic} value(s) are re-extracted from each live response and passed on",
            "# in shell variables, so tickets and tokens are the ones the server just",
            "# issued rather than the stale ones from the capture.",
        ]
    else:
        lines.append("# No value in this chain could be traced to an earlier step's response.")
    lines += [
        "",
        "set -euo pipefail",
        'JAR="$(mktemp)"',
        'WORK="$(mktemp -d)"',
        "echo \"cookie jar: $JAR\"",
        "echo \"responses:  $WORK\"",
        _GRAB,
    ]

    for step, node in enumerate(spine):
        entry = graph.entries[node]
        human = step + 1

        lines.append(f"# --- step {human}/{len(spine)}: {entry.method} {entry.path}")
        if step + 1 < len(spine):
            following = spine[step + 1]
            for edge in graph.edges_of(following).get(node, [])[:4]:
                lines.append(f"#     provides: {edge.why}")
        if entry.aborted:
            lines.append("#     NOTE: incompletely captured (status 0) in the original export")
        for note in bindings.external.get(step, []):
            lines.append(f"#     NOTE: {note}")

        # One flag per line: captured tokens are routinely kilobytes long, so a
        # single-line curl would be unreadable and uneditable.
        flags = _flags(entry, bindings, human)
        lines.append("curl \\")
        lines.extend(f"  {flag} \\" for flag in flags[:-1])
        lines.append(f"  {flags[-1]}")

        for variable, name, source, fallback in bindings.extractions.get(step, []):
            lines.append(
                f'{variable}="$(grab "$WORK/step{human:02d}" {shlex.quote(name)} '
                f'{shlex.quote(fallback)})"   # from the {source}'
            )
            lines.append(f'echo "  {variable}=${{{variable}}}"')
        lines.append("")

    return "\n".join(lines)


def as_har(log: dict, ids: list[int], target_url: str, description: str) -> dict:
    """A valid HAR containing only the selected requests, verbatim.

    Entries keep their original JSON, so the export reopens in this tool, in the
    browser's network panel, or in any other HAR viewer. Order is preserved:
    a replayable subset has to stay in capture order.
    """
    entries = log.get("entries") or []
    wanted = sorted(i for i in ids if 0 <= i < len(entries))
    kept = [entries[i] for i in wanted]
    pagerefs = {entry.get("pageref") for entry in kept}

    return {
        "log": {
            "version": log.get("version", "1.2"),
            "creator": {"name": "request-tree", "version": "1.0"},
            "browser": log.get("browser"),
            "pages": [
                page
                for page in (log.get("pages") or [])
                if page.get("id") in pagerefs
            ],
            "entries": kept,
            "comment": (
                f"{description}\nTarget: {target_url}\n"
                f"{len(kept)} of {len(entries)} requests from the original capture."
            ),
        }
    }
