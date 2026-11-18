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
import textwrap
import urllib.parse
from dataclasses import dataclass, field

from . import har
from .graph import CREDENTIAL_PARAM, IDENTITY_PARAM, DependencyGraph
from .provenance import token_candidates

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

#: The longest value still treated as an identifier. A session id, a device
#: fingerprint, an API key: all far shorter. Anything longer that nothing in the
#: capture produced is payload -- the data the request exists to send.
_MAX_IDENTIFIER = 256

_SHELL_UNSAFE = re.compile(r'(["\\`$])')

#: A minted value that is plainly a URL or a path is not a capability: it names
#: a public endpoint, it travels in redirects, and knowing it grants nothing.
#: Anything else that a page minted is opaque by definition -- it only became a
#: candidate by being long and high-entropy -- and an opaque identifier is
#: usually a bearer value, so the default has to be the careful one.
_PUBLIC_SHAPE = re.compile(r"^(?:[a-z][a-z0-9+.-]*://|/)", re.I)

#: Word boundaries inside an identifier: an all-caps run, a Capitalised word, a
#: lowercase run, a single capital, a number.
_CHUNK = re.compile(r"[A-Z]{2,}(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|[A-Z]|\d+")


def _is_fixed_value(value: str) -> bool:
    """Is this the kind of value that is the same for everyone, every time?

    A URL or path names a public endpoint, and a value made of words --
    `SAMLv2ProviderConfiguration`, `_shib_idp_rememberConsent` -- is a name the
    site chose, not something minted for one session. Those are safe to carry in
    a script someone else will run next month. Everything else that reaches this
    test was already judged long and high-entropy, and is treated as tied to the
    session that made the capture: a ticket, a CSRF token, a jsessionid, a
    flow id like `e1s4`. The test errs that way on purpose -- a fixed name taken
    for a session value costs a warning; the reverse ships somebody's session.
    """
    if _PUBLIC_SHAPE.match(value):
        # A URL names a public endpoint -- but its query can carry exactly the
        # things this test exists to catch: `?conversation=e1s2`, `?groupe=843`,
        # `;jsessionid=...`. So it is fixed only if everything riding on it is.
        split = urllib.parse.urlsplit(value)
        riders = urllib.parse.parse_qsl(split.query, keep_blank_values=True)
        riders += [
            tuple(part.partition("=")[::2]) for part in split.path.split(";")[1:]
        ]
        return all(not rider or _is_fixed_value(rider) for _, rider in riders)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        return False
    chunks = _CHUNK.findall(value)
    if "".join(chunks) != re.sub(r"[_.-]", "", value):
        return False
    numbers = [chunk for chunk in chunks if chunk.isdigit()]
    if len(numbers) > 1 or any(len(chunk) > 2 for chunk in numbers):
        return False
    return all(
        len(chunk) <= 2 or re.search(r"[aeiouyAEIOUY]", chunk)
        for chunk in chunks
        if chunk.isalpha()
    )


#: The parts of a URL that carry session state: everything from a `;` matrix
#: parameter (`;jsessionid=...`) or a `?` query onwards.
_URL_STATE = re.compile(r"(https?://[^\s;?'\"]*|/[^\s;?'\"]*)[;?][^\s'\"]*")


#: Names that carry session state. Their captured value is never written into a
#: script -- not as a choice among several a page lists (a different token on
#: each link is not a choice), and not as a fallback either, however much it
#: looks like a word: Moodle's `sesskey` is ten letters and digits that the word
#: test reads as `WQ`, `IGGA`, `Nv`... and it is a live session key.
_SESSION_NAME = re.compile(
    r"ticket|token|csrf|xsrf|session|sesskey|sid$|^sid|saml|execution|state|nonce"
    r"|^code$|jwt|sig(?:nature)?$|^key$",
    re.I,
)


def _offered(body: str, name: str) -> set[str]:
    """The values a page offers for ``name`` when it offers more than one.

    Links (`?idp=<a>`, `?idp=<b>`) and radio buttons. One value is not a choice,
    it is just the value -- and it is often a session token -- so it is not
    returned.
    """
    if not body or name not in body:
        return set()
    key = re.escape(name)
    found = {
        urllib.parse.unquote(match)
        for match in re.findall(rf"[?&]{key}=([^&\"'\s<>#]+)", body)
    }
    found.update(re.findall(rf"name=[\"']{key}[\"'][^>]*value=[\"']([^\"']*)", body))
    found.update(re.findall(rf"value=[\"']([^\"']*)[\"'][^>]*name=[\"']{key}[\"']", body))
    found.discard("")
    return found if len(found) > 1 else set()


def _scrub(text: str) -> str:
    """Free text with the session-bound parts of any URL in it removed.

    For comments and labels. They are never sent, but a script is a file people
    share, and `check 35 200 'GET /MesNotes;jsessionid=219F...'` or a comment
    quoting a `Referer` with a ticket in it leaks exactly what the requests
    themselves no longer carry.
    """
    return _URL_STATE.sub(lambda match: match.group(1), text or "")


def _is_credential(name: str) -> bool:
    return bool(CREDENTIAL_PARAM.search(name or "") or IDENTITY_PARAM.search(name or ""))


def _env_name(name: str) -> str:
    """Environment variable a credential field is read from."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", name or "").strip("_").upper() or "VALUE"
    return f"RT_{cleaned}"


def _unique_env_name(name: str, taken: set[str]) -> str:
    """An environment variable name for a minted value, distinct from the others.

    Two requests can send different values under one parameter name -- CAS puts a
    different `service` on each leg of the flow -- and collapsing them onto one
    variable makes the last assignment win, so every earlier step sends the wrong
    value. They are different values, so they get different variables.
    """
    base = _env_name(name)
    candidate, suffix = base, 2
    while candidate in taken:
        candidate = f"{base}_{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate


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


@dataclass
class _Binding:
    """One way a literal can be replaced: a variable, and where it may be used."""

    variable: str
    #: The step after which the variable exists (-1: before the first request).
    available_after: int
    #: Steps whose own dependency points at this binding's producer.
    consumers: set[int] = field(default_factory=set)
    #: Only usable in ``consumers``. True for URLs: an address appears as text in
    #: requests that have nothing to do with it, and swapping it there rebuilds
    #: them -- once, a whole URL became a variable read from an unrelated page.
    scoped: bool = False


class _Bindings:
    """Which captured values become shell variables, and where they come from."""

    def __init__(self, graph: DependencyGraph, spine: list[int]):
        self.position = {node: index for index, node in enumerate(spine)}
        # literal text -> (variable name, the step index after which that
        # variable exists). The second half is not optional bookkeeping: a value
        # the chain extracts from step 7 very often also appears in the requests
        # of steps 1 and 5 -- a return URL passed along the whole flow, say --
        # and substituting it there references a variable that has not been
        # assigned yet. Under `set -u` that kills the script at the first such
        # step, before a single request is made and before anything is printed,
        # which is the least informative way this could possibly fail.
        #
        # A literal can have several bindings: the same value may reach two
        # requests from two different responses, and each request uses the one
        # its own dependency names -- the nearest producer, as the engine traced
        # it. Collapsing them to the first one seen once sent a value read from
        # a page that only *linked* to it, where the right one was in a form the
        # identity provider had just returned.
        self.substitutions: dict[str, list[_Binding]] = {}
        # step index -> [(variable, name, source, fallback)] to extract after it
        self.extractions: dict[int, list[tuple[str, str, str, str]]] = {}
        # step index -> [comment] for values this chain cannot produce
        self.external: dict[int, list[str]] = {}
        # [(variable, name, value, establishing step)] -- values the page minted
        # itself, which no response can be asked for. The step is the one that
        # first sends it, and so the one that tells the server it exists.
        self.minted: list[tuple[str, str, str, int | None]] = []
        # [(parameter name, value, variable, available after)] -- short ids,
        # swapped only where they are the value of that parameter. Plain text
        # substitution would also rewrite the `843` inside a `18435`.
        self.scoped: list[tuple[str, str, str, int]] = []
        # [(variable, name, location, step)] -- values nothing in the capture
        # produced and that look tied to a session or a device. Not sent as
        # captured: empty unless the caller supplies one.
        self.untraced: list[tuple[str, str, str, int]] = []
        # variable -> its percent-encoded twin, for requests that carried the
        # value encoded (inside another URL's query, say)
        self.encoded: dict[str, str] = {}
        # variables whose captured value was one of several the producing page
        # offered -- read with `pick`, which looks for that same option live
        self.choices: set[str] = set()

        taken: set[str] = set()
        minted_values: set[str] = set()
        named: dict[tuple[int, str], str] = {}
        #: (producer step, value) -> variable, so one response is read once
        by_source: dict[tuple[int, str], str] = {}

        for node in spine:
            step = self.position[node]
            for parent, edges in sorted(graph.edges_of(node).items()):
                for edge in edges:
                    if edge.kind not in ("token", "client-value") or not edge.meta:
                        continue
                    value = edge.meta.get("value") or ""
                    raw = edge.meta.get("raw") or ""
                    name = edge.meta.get("name") or "value"

                    source_name = edge.meta.get("source_name")
                    if edge.kind == "token" and source_name and parent in self.position:
                        # A short id: read it live under the name the producing
                        # page gives it, and put it back only into this parameter.
                        key = (self.position[parent], source_name)
                        variable = named.get(key)
                        if variable is None:
                            variable = named[key] = _var_name(source_name, taken)
                            self.extractions.setdefault(self.position[parent], []).append(
                                (variable, source_name, "body", value)
                            )
                        entry = (name, value, variable, self.position[parent])
                        if entry not in self.scoped:
                            self.scoped.append(entry)
                        continue

                    if len(value) < _MIN_SUBSTITUTION:
                        continue

                    if edge.kind == "client-value" and not _is_credential(name):
                        if _PUBLIC_SHAPE.match(value):
                            # A service URL or a return path. The edge is still
                            # worth drawing -- it is a real dependency -- but
                            # there is nothing to protect and no reason to make
                            # the operator retype a URL, so it stays inline.
                            continue
                        # Nothing produced it, so there is nothing to extract.
                        # It is an input: one variable, demanded rather than
                        # defaulted, because an opaque identifier the page
                        # minted is usually all that stands between someone and
                        # the record it names.
                        if value in minted_values:
                            continue
                        minted_values.add(value)
                        # Prefixed, because this one is read from the
                        # environment and a bare SESSION_ID would quietly pick
                        # up whatever the caller happens to have exported.
                        variable = _unique_env_name(name, taken)
                        self.minted.append(
                            (variable, name, value, self.position.get(parent))
                        )
                        # Assigned before the first request, so always in scope.
                        for literal in (raw, value):
                            if len(literal) >= _MIN_SUBSTITUTION:
                                self._bind(literal, variable, -1, None, scoped=False)
                        continue

                    if parent not in self.position:
                        # Produced outside the chain: nothing to extract from.
                        self.external.setdefault(step, []).append(
                            f'"{name}" came from request #{parent}, which is not in this '
                            f"chain -- left as captured"
                        )
                        continue

                    # Read from this edge's own producer -- once per producer,
                    # however many requests it feeds.
                    producer = self.position[parent]
                    variable = by_source.get((producer, value))
                    if variable is None:
                        variable = by_source[(producer, value)] = _var_name(name, taken)
                        self.extractions.setdefault(producer, []).append(
                            (variable, name, edge.meta.get("source") or "body", value)
                        )
                        if (
                            not _SESSION_NAME.search(name)
                            and not _is_credential(name)
                            and value in _offered(graph.index.bodies_unescaped[parent], name)
                        ):
                            self.choices.add(variable)
                    # Both forms: the decoded value is what matched the response,
                    # the raw form is what literally appears in the request. When
                    # the raw form is the value percent-encoded, it gets a twin
                    # variable holding the live value encoded the same way.
                    raw_variable = variable
                    if raw and raw != value and urllib.parse.unquote(raw) == value:
                        raw_variable = self.encoded.setdefault(
                            variable, _var_name(f"{variable}_ENC", taken)
                        )
                    scoped = bool(_PUBLIC_SHAPE.match(value))
                    for literal, target in ((raw, raw_variable), (value, variable)):
                        if len(literal) >= _MIN_SUBSTITUTION:
                            self._bind(literal, target, producer, step, scoped=scoped)

    def _bind(
        self, literal: str, variable: str, available_after: int,
        consumer: int | None, *, scoped: bool,
    ) -> None:
        """Record that ``literal`` may become ``variable``, for ``consumer``."""
        for binding in self.substitutions.setdefault(literal, []):
            if binding.variable == variable:
                if consumer is not None:
                    binding.consumers.add(consumer)
                return
        self.substitutions[literal].append(
            _Binding(variable, available_after, {consumer} if consumer is not None else set(), scoped)
        )

    def _choose(self, bindings: list[_Binding], position: int | None) -> str | None:
        """The variable a literal becomes at ``position``, if any.

        Only variables already assigned. A scoped binding only in the requests
        that depend on it. Among the rest, the one this request's own dependency
        names, then the most recently produced.
        """
        best: _Binding | None = None
        best_rank: tuple[bool, int] | None = None
        for binding in bindings:
            if position is not None:
                if binding.available_after >= position:
                    continue
                if binding.scoped and position not in binding.consumers:
                    continue
            rank = (position is not None and position in binding.consumers,
                    binding.available_after)
            if best_rank is None or rank > best_rank:
                best, best_rank = binding, rank
        return best.variable if best else None

    def note_untraced(self, graph: DependencyGraph, spine: list[int]) -> None:
        """Find the values nothing produced, and stop sending them as captured.

        A device fingerprint the login page computed, a key baked into a script:
        no response in the capture holds them, so there is nothing to re-extract,
        and the captured one is the capturing person's. Each becomes an optional
        variable, empty unless supplied -- for a fingerprint, empty is what a
        browser with JavaScript turned off sends.
        """
        taken = {b.variable for bindings in self.substitutions.values() for b in bindings}
        for step, node in enumerate(spine):
            for location, name, value, raw in token_candidates(graph.entries[node]):
                if _is_credential(name) or _is_fixed_value(value):
                    continue
                if value in self.substitutions or raw in self.substitutions:
                    continue
                if len(value) < _MIN_SUBSTITUTION:
                    continue
                if len(raw or value) > _MAX_IDENTIFIER:
                    # Too long to be an identifier: this is what the request
                    # exists to send -- a document, a ciphertext -- and blanking
                    # it would replay a different request altogether. It stays,
                    # and the header says so.
                    continue
                variable = _unique_env_name(name, taken)
                for literal in (raw, value):
                    if len(literal) >= _MIN_SUBSTITUTION:
                        self._bind(literal, f"{variable}:-", -1, None, scoped=False)
                self.untraced.append((variable, name, location, step))

    def _scope(self, text: str, position: int | None) -> tuple[str, dict[str, str]]:
        """Mark short ids where they are a parameter's value, and only there."""
        extra: dict[str, str] = {}
        for index, (name, value, variable, available_after) in enumerate(self.scoped):
            if position is not None and available_after >= position:
                continue
            sentinel = f"\x00{index}\x00"
            for pattern in (
                rf"((?:^|(?<=[?&;\s\"']))" + re.escape(name) + r"=)" + re.escape(value) + r"(?![\w.])",
                r'("' + re.escape(name) + r'"\s*:\s*"?)' + re.escape(value) + r"(?![\w.])",
            ):
                text, count = re.subn(pattern, lambda m: m.group(1) + sentinel, text)
                if count:
                    extra[sentinel] = variable
        return text, extra

    def interpolate(
        self,
        text: str,
        extra: dict[str, str] | None = None,
        position: int | None = None,
    ) -> str:
        """A shell literal for ``text`` with known values swapped for variables.

        ``extra`` adds substitutions for this call only, and is not subject to
        the length floor the shared ones are: it carries the credential fields
        of one request's own body, where replacing a short value is safe because
        the scope is a single body rather than every step.

        ``position`` is the index of the step being rendered. Only variables
        already assigned by then are used; the rest stay as the captured
        literal, which is the best available answer for a step that runs before
        anything could have produced a fresher one. Omitting it means "no step
        in particular", and then every substitution applies.
        """
        if not text:
            return "''"
        text, scoped = self._scope(text, position)
        table = {}
        for literal, bindings in self.substitutions.items():
            variable = self._choose(bindings, position)
            if variable is not None:
                table[literal] = variable
        table.update(scoped)
        table.update(extra or {})
        literals = sorted(table, key=len, reverse=True)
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
            pieces.append((table[hit], True))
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


_WORKSPACE = r'''
# Everything this script writes -- the cookie jar and every saved response --
# holds live session cookies and freshly issued tokens. It all goes in one
# directory that is removed on the way out, whatever happens.
#
# A run killed with SIGKILL cannot clean up after itself, since that signal
# cannot be trapped, so each run first sweeps away leftovers from earlier ones.
# Only this script's own directories are touched, and only once they have been
# untouched for an hour, so a concurrent run is never disturbed.
umask 077
find "${TMPDIR:-/tmp}" -maxdepth 1 -type d -name 'request-tree-*' -uid "$(id -u)" -mmin +60 -exec rm -rf {} + 2>/dev/null || true

WORK="$(mktemp -d "${TMPDIR:-/tmp}/request-tree-XXXXXXXX")"
JAR="$WORK/cookies"
: > "$JAR"

CLEANED=0
cleanup() {
  [ "$CLEANED" = 1 ] && return 0
  CLEANED=1
  if [ "${KEEP_RESPONSES:-0}" = "1" ]; then
    printf '\nresponses kept in %s\n' "$WORK" >&2
    printf 'they hold live cookies and tokens -- delete them when you are done\n' >&2
    return 0
  fi
  rm -rf "$WORK"
}
# `exit` inside the signal traps runs the EXIT trap, so cleanup happens once.
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

if [ "${KEEP_RESPONSES:-0}" = "1" ]; then
  echo "responses: $WORK (kept -- they contain live credentials)"
else
  echo "responses: $WORK (deleted when this script exits)"
fi

DIVERGED=0

# Compare what a step returned with what the capture recorded. A replay that has
# lost its session typically answers with a redirect to the identity provider,
# or a 200 carrying a login page -- either way the values the next step needs
# are not there. Saying so at the step where it happened is far more useful than
# a pile of extraction warnings further down.
check() {
  local n="$1" expected="$2" what="$3" got=""
  got=$(cat "$WORK/step${n}.code" 2>/dev/null || true)
  : "${got:=000}"
  if [ "$got" = skip ]; then
    return 0
  elif [ "$expected" = "000" ]; then
    # The browser recorded this one incompletely, so there is nothing to compare
    # against and no reason to call the replay divergent.
    printf 'step %s: HTTP %-3s %s   (not fully captured, nothing to compare)\n' \
      "$n" "$got" "$what"
  elif [ "$got" = "$expected" ]; then
    printf 'step %s: HTTP %-3s %s\n' "$n" "$got" "$what"
  else
    printf 'step %s: HTTP %-3s %s   <-- the capture had %s\n' "$n" "$got" "$what" "$expected" >&2
    DIVERGED=1
  fi
}

# A step whose URL came out empty -- a redirect that did not happen, a value
# that could not be read. Say so and skip it: curl's own complaint ("blank
# argument where content is expected") names neither the step nor the cause.
nourl() {
  printf 'step %s: skipped -- its URL came out empty; the notes above say why\n' "$1" >&2
  printf 'skip' > "$WORK/step$1.code"
  DIVERGED=1
}

# A skipped step has no response, so there is nothing to compare, follow or
# read -- and saying so once, at the step, is enough.
skipped() {
  [ "$(cat "$1.code" 2>/dev/null)" = skip ]
}

# curl exited non-zero. Whether that matters depends entirely on how far it got,
# so say how far rather than guessing: OpenSSL 3.x reports a TLS connection
# closed without close_notify as error 56, and some servers do that routinely
# after sending a complete response. If a status and a body arrived, nothing is
# missing, and calling it a truncated response sends you looking for a problem
# that is not there.
failed() {
  local n="$1" code="$2" status="" size=0
  status=$(cat "$WORK/step${n}.code" 2>/dev/null || true)
  if [ -s "$WORK/step${n}.body" ]; then
    size=$(wc -c < "$WORK/step${n}.body" 2>/dev/null | tr -d ' ' || echo 0)
  fi
  if [ -n "$status" ] && [ "$status" != "000" ]; then
    printf 'step %s: curl exited %s after HTTP %s with %s bytes -- the response arrived\n' \
      "$n" "$code" "$status" "$size" >&2
  else
    printf 'step %s: curl exited %s with no status -- the request did not complete\n' \
      "$n" "$code" >&2
  fi
}
'''


_EPILOGUE = r'''
if [ "$MISSING_LIVE" != 0 ]; then
  cat >&2 <<NOTE

$MISSING_LIVE value(s) could not be read from the live responses, and no
captured value was sent in their place: those were tied to the session that
made the capture, so they would only ever have worked for that person, that day.
The notes above say which, and the variable to set to supply one yourself.
NOTE
fi
if [ "$DIVERGED" = 1 ]; then
  cat >&2 <<'NOTE'

Some steps did not return what the capture recorded, so this replay has diverged
from it. The usual causes, in order of likelihood:
  * the session was never established -- check the note at the top of this script
  * a ticket or token has expired and the server rejected it
  * the server treats curl differently from a browser (User-Agent, TLS, or a
    header this script does not replay)

A step that reports "curl exited 56" means the server closed the TLS connection
without a close_notify, which OpenSSL 3.x treats as an error. That line says
whether a status and a body arrived anyway; when they did, nothing is missing.

The saved responses would usually say which of these it was, but they are
deleted on exit because they hold live cookies and tokens. To keep them:

    KEEP_RESPONSES=1 ./this-script.sh

NOTE
fi
'''

_GRAB = r'''
# Pull a value out of a saved response. Tries the shapes these values actually
# take: a query parameter on a redirect, an HTML form field either way round,
# and an object property with the name quoted or bare.
#
#   grab PREFIX NAME FALLBACK [OVERRIDE]
#
# FALLBACK is empty for anything tied to a session -- a ticket, a CSRF token, a
# flow id. The captured one would be stale, and specific to whoever made the
# capture, so it is not in this script at all: a failed extraction leaves the
# value empty and says so, rather than sending something that only ever worked
# for one person once. Only fixed values -- a URL, a name the site chose -- carry
# a fallback. OVERRIDE names an environment variable that is used if, and only
# if, the live response does not give the value up.
#
# Two quite different things can go wrong, and they need different answers, so
# they are reported differently: the name may not appear anywhere a value could
# follow it -- meaning the live flow differs from the captured one, or the page
# assembles the value in script -- or it may be there in a shape none of the
# patterns match, which is a gap worth fixing.
#
# Telling those apart needs exactly the question the patterns ask -- is the name
# here *with a value after it* -- and nothing looser. A substring search for the
# name answers yes far too readily ("auth" occurs inside "Authentication"), and
# a page may write the key without a value, as in
#
#     self.location.href = self.location.href.split('?')[0] + '?auth=' + providerName;
#
# where the value only exists once the browser runs the script.
grab() {
  local prefix="$1" name="$2" fallback="$3" override="${4:-}" value="" named=0 rest code
  for file in "${prefix}.headers" "${prefix}.body"; do
    [ -s "$file" ] || continue
    grep -qE -- "[?&]${name}=[^&\"'[:space:]]|name=[\"']${name}[\"'][^>]*value=[\"']|value=[\"'][^\"']*[\"'][^>]*name=[\"']${name}[\"']|(^|[^A-Za-z0-9_])[\"']?${name}[\"']?[[:space:]]*:=?[[:space:]]*[\"']?[A-Za-z0-9+/_-]|(^|[^A-Za-z0-9_])${name}[[:space:]]*=[[:space:]]*[\"']?[A-Za-z0-9_.-]" \
      "$file" 2>/dev/null && named=1
    # Each shape escapes its value its own way, and the rest of this script works
    # with the value itself, as the capture did. A query parameter is
    # percent-encoded (`next=https%3A%2F%2F...`); an HTML attribute is
    # entity-escaped (`...?a=1&amp;b=2` -- a RelayState URL sent back like that
    # is refused); a JSON string may escape its slashes (`https:\/\/...`).
    # Where a request needs an encoded form, the script re-encodes explicitly.
    value=$(sed -n "s/.*[?&]${name}=\([^&\"'[:space:]]*\).*/\1/p" "$file" 2>/dev/null | head -1 || true)
    if [ -n "$value" ]; then
      value="$(printf '%b' "${value//%/\\x}")"
      break
    fi
    value=$(sed -n "s/.*name=[\"']${name}[\"'][^>]*value=[\"']\([^\"']*\)[\"'].*/\1/p" "$file" 2>/dev/null | head -1 || true)
    [ -n "$value" ] || value=$(sed -n "s/.*value=[\"']\([^\"']*\)[\"'][^>]*name=[\"']${name}[\"'].*/\1/p" "$file" 2>/dev/null | head -1 || true)
    if [ -n "$value" ]; then
      # Numeric entities, any of them and either case of hex: a Shibboleth IdP
      # writes a RelayState as `https&#x3a;&#x2f;&#x2f;...`. Left to right, once,
      # so an escaped ampersand is not decoded twice.
      rest="$value" value=""
      while [[ "$rest" =~ \&#([xX][0-9A-Fa-f]{1,6}|[0-9]{1,7})\; ]]; do
        value+="${rest%%"${BASH_REMATCH[0]}"*}"
        code="${BASH_REMATCH[1]}"
        case "$code" in [xX]*) code=$((16#${code:1})) ;; *) code=$((10#$code)) ;; esac
        value+="$(printf "\\U$(printf '%08x' "$code")")"
        rest="${rest#*"${BASH_REMATCH[0]}"}"
      done
      value+="$rest"
      value=$(printf '%s' "$value" | sed -e 's/&quot;/"/g' -e "s/&apos;/'/g" \
        -e 's/&lt;/</g' -e 's/&gt;/>/g' -e 's/&amp;/\&/g')
      break
    fi
    value=$(sed -n "s/.*[\"']${name}[\"'][[:space:]]*:[[:space:]]*[\"']\([^\"']*\)[\"'].*/\1/p" "$file" 2>/dev/null | head -1 || true)
    # An unquoted key: every JavaScript object literal, and JSON written by hand.
    [ -n "$value" ] || value=$(sed -n "s/.*[^A-Za-z0-9_]${name}[[:space:]]*:[[:space:]]*[\"']\([^\"']*\)[\"'].*/\1/p" "$file" 2>/dev/null | head -1 || true)
    # A script assignment, quoted or not: `var IdGroupe = <id>;`.
    [ -n "$value" ] || value=$(sed -n "s/.*[^A-Za-z0-9_]${name}[[:space:]]*=[[:space:]]*[\"']\{0,1\}\([A-Za-z0-9_.-][A-Za-z0-9_.-]*\).*/\1/p" "$file" 2>/dev/null | head -1 || true)
    if [ -n "$value" ]; then
      value=$(printf '%s' "$value" | sed 's#\\/#/#g')
      break
    fi
  done
  if [ -n "$value" ]; then
    printf '%s' "$value"
    return 0
  fi

  if skipped "$prefix"; then
    printf 'note: %s could not be read: %s was skipped.\n' "$name" "$prefix" >&2
  elif [ "$named" = 0 ]; then
    printf 'note: %s is not in the response at %s anywhere a value could be read\n' \
      "$name" "$prefix" >&2
    printf '      from. Either the live flow differs from the captured one -- often\n' >&2
    printf '      server-side state built up by pages this chain does not visit -- or\n' >&2
    printf '      the page builds the value in script, where no pattern reaches it.\n' >&2
  else
    printf 'warning: %s is named in %s but none of the patterns could read its value;\n' \
      "$name" "$prefix" >&2
    printf '         this is a gap in the extractor rather than a change upstream --\n' >&2
    printf '         that file is worth a look.\n' >&2
  fi

  if [ -n "$override" ] && [ -n "${!override-}" ]; then
    printf '      Using %s, as supplied.\n' "$override" >&2
    value="${!override}"
  elif [ -n "$fallback" ]; then
    printf '      Sending the captured value instead: it is a fixed name, not a\n' >&2
    printf '      session value, so it is the same for everyone.\n' >&2
    value="$fallback"
  else
    printf '      No captured value is sent in its place: it would be stale, and\n' >&2
    printf '      specific to the session that made the capture, so the step that\n' >&2
    printf '      needs it will most likely fail. To supply one yourself:\n' >&2
    printf '          %s=... %s\n' "${override:-the variable}" "$0" >&2
    MISSING_LIVE=$((MISSING_LIVE + 1))
  fi
  printf '%s' "$value"
}
MISSING_LIVE=0

# A value the person making the capture *chose* among several the page offered:
# which identity provider to sign in with, which language, which account. A
# login page listing ten institutions has ten `idp=` links, and the first one is
# somebody else's university.
#
#   pick PREFIX NAME CHOSEN [OVERRIDE]
#
# CHOSEN is the option picked in the capture. It is not a session value -- the
# page shows the same options to everyone -- and it is only used if the live page
# still offers it, so it cannot go stale silently. OVERRIDE, when set, picks
# another option instead.
pick() {
  local prefix="$1" name="$2" chosen="$3" override="${4:-}" offered="" candidate count=0
  if [ -n "$override" ] && [ -n "${!override-}" ]; then
    printf '%s' "${!override}"
    return 0
  fi
  offered=$(cat "${prefix}.headers" "${prefix}.body" 2>/dev/null | sed 's/&amp;/\&/g' \
    | { grep -oE "[?&]${name}=[^&\"'[:space:]<>#]+|name=[\"']${name}[\"'][^>]*value=[\"'][^\"']*|value=[\"'][^\"']*[\"'][^>]*name=[\"']${name}[\"']" || true; } \
    | sed -E -e "s/^[?&]${name}=//" -e "s/^name=.*value=[\"']//" \
             -e "s/^value=[\"']([^\"']*).*/\\1/" | sort -u)
  while IFS= read -r candidate; do
    [ -n "$candidate" ] || continue
    count=$((count + 1))
    candidate="$(printf '%b' "${candidate//%/\\x}")"
    if [ "$candidate" = "$chosen" ]; then
      printf '%s' "$chosen"
      return 0
    fi
  done <<<"$offered"
  if skipped "$prefix"; then
    printf 'note: %s could not be read: %s was skipped.\n' "$name" "$prefix" >&2
  elif [ "$count" = 0 ]; then
    printf 'note: %s offers no %s to choose from any more; the live flow differs\n' \
      "$prefix" "$name" >&2
    printf '      from the captured one.\n' >&2
  else
    printf 'note: %s offers %s values for %s, and the one chosen in the capture\n' \
      "$prefix" "$count" "$name" >&2
    printf '      is not among them: the site changed its options, or this account\n' >&2
    printf '      sees different ones. Offered:\n' >&2
    printf '%s\n' "$offered" | head -10 | sed 's/^/          /' >&2
  fi
  if [ -n "$override" ]; then
    printf '      Pick one yourself:  %s=... %s\n' "$override" "$0" >&2
  fi
  MISSING_LIVE=$((MISSING_LIVE + 1))
}

# Percent-encoding, byte by byte, for a request that carried a value inside
# another URL. (`grab` decodes only `%XX`: a `+` in a token is far more often a
# literal plus than an encoded space.)
urlencode() {
  local LC_ALL=C text="$1" out="" char index
  for (( index = 0; index < ${#text}; index++ )); do
    char="${text:index:1}"
    case "$char" in
      [A-Za-z0-9.~_-]) out+="$char" ;;
      *) out+=$(printf '%%%02X' "'$char") ;;
    esac
  done
  printf '%s' "$out"
}

# The URL a redirect sends the next step to, read from the live response --
# never the captured one. A redirect target is where session state rides along:
# `;jsessionid=<id>`, a flow id like `?execution=<step>`, a ticket. Following the
# live Location is exactly what the browser did, and it is the only way the
# next step lands where this server, this time, wants it to.
location() {
  local prefix="$1" base="$2" target="" origin=""
  target=$(sed -n 's/^[Ll][Oo][Cc][Aa][Tt][Ii][Oo][Nn]:[[:space:]]*//p' \
    "${prefix}.headers" 2>/dev/null | tail -1 | tr -d '\r')
  if [ -z "$target" ]; then
    skipped "$prefix" && return 0
    printf 'note: %s did not redirect, so the step after it has no URL to go to.\n' \
      "$prefix" >&2
    printf '      The capture had a redirect here; see the status reported for it.\n' >&2
    return 0
  fi
  origin=$(printf '%s' "$base" | sed -E 's|^([A-Za-z][A-Za-z0-9+.-]*://[^/?#;]+).*|\1|')
  case "$target" in
    [A-Za-z]*://*) ;;
    //*) target="${base%%//*}${target}" ;;
    /*) target="${origin}${target}" ;;
    *) base="${base%%[?#]*}"; target="${base%/*}/${target}" ;;
  esac
  printf '%s' "$target"
}
'''


_NEED = r'''
# The values this script will not supply for itself. A name alone is a poor
# instruction -- "password" is obvious, "session_id" is not -- so each one is
# explained here, and the explanation is what you see if you leave it out.
#
# All of them are reported at once. Discovering them one run at a time, against
# a remote server, is a waste of everyones afternoon.
MISSING=0
need() {
  local name="$1" what="$2"
  if [ -n "${!name-}" ]; then
    return 0
  fi
  MISSING=$((MISSING + 1))
  printf '\nmissing: %s\n' "$name" >&2
  while IFS= read -r line; do
    printf '      %s\n' "$line" >&2
  done <<EOF
$what
EOF
}
'''


_NEED_EPILOGUE = r'''
if [ "$MISSING" != 0 ]; then
  printf '\n%s value(s) missing. Supply them on the command line:\n\n' "$MISSING" >&2
  printf '    %s %s\n\n' "$NEEDED" "$0" >&2
  printf 'Nothing has been sent yet.\n' >&2
  exit 1
fi
'''


def _shape_hint(value: str) -> str:
    """How to produce a value of the same shape as the captured one.

    The shape is all that is disclosed -- how long it is and which characters it
    uses -- which is what someone needs in order to generate a compatible
    replacement, and is not the value itself.
    """
    if re.fullmatch(r"[0-9a-fA-F]{8,}", value) and len(value) % 2 == 0:
        return f"openssl rand -hex {len(value) // 2}"
    if re.fullmatch(r"[0-9a-fA-F-]{36}", value) and value.count("-") == 4:
        return "uuidgen"
    return f"openssl rand -hex 32   (the captured one was {len(value)} characters)"


def _wrap(paragraphs: list[str], width: int = 68) -> str:
    """Join explanation paragraphs, each wrapped to stay readable when indented.

    Hostnames and URLs must not be broken: `cas.imtbs-tsp.eu` split across two
    lines at the hyphen stops being something you can recognise or paste.
    """
    return "\n".join(
        textwrap.fill(
            paragraph, width=width, break_on_hyphens=False, break_long_words=False
        )
        for paragraph in paragraphs
        if paragraph
    )


def _listed(items: list[str]) -> str:
    """`a`, `a and b`, `a, b and c`."""
    items = list(dict.fromkeys(items))
    if len(items) <= 1:
        return items[0] if items else ""
    return f"{', '.join(items[:-1])} and {items[-1]}"


def _sent_at(uses: list[tuple[int, str]]) -> str:
    """Which steps send a value: `sent at step 7`, `sent at steps 7 and 20`."""
    steps = [str(step) for step, _ in uses]
    plural = "step" if len(steps) == 1 else "steps"
    return f"sent at {plural} {_listed(steps)}"


def _sign_in_page(entry) -> str:
    """Where a person would type these credentials: the page the form is on.

    The Referer of the POST is that page; without one, the address the form
    posts to. Scheme, host and path only -- a query string or a `;jsessionid=`
    carries flow ids and sessions, which help nobody find the page and should
    not be printed.
    """
    referer = next(
        (h.get("value") or "" for h in entry.reqHeaders
         if (h.get("name") or "").lower() == "referer"),
        "",
    )
    split = urllib.parse.urlsplit(referer or entry.url)
    if not split.netloc:
        split = urllib.parse.urlsplit(entry.url)
    path = split.path.split(";", 1)[0] or "/"   # `;jsessionid=` is a session
    return f"{split.scheme}://{split.netloc}{path}"


def _explain_credential(
    name: str, uses: list[tuple[int, str, str]], partner: str | None = None
) -> str:
    """What to put in a credential variable -- which account, on which site."""
    hosts = _listed([host for _, host, _ in uses])
    pages = _listed([page for _, _, page in uses])
    sent = _sent_at([(step, host) for step, host, _ in uses])
    if CREDENTIAL_PARAM.search(name):
        return _wrap([
            f"the password you sign in to {hosts} with -- the sign-in form at "
            f'{pages} (field "{name}", {sent}).',
            (f"It goes with {partner}: the same account. " if partner else "")
            + "To be sure it is the right one, open that address in a browser and "
            "sign in there by hand.",
            "No script carries a password, even when the capture still holds one, so "
            "it is always asked for.",
        ])
    return _wrap([
        f"the account name you sign in to {hosts} with -- the sign-in form at "
        f'{pages} (field "{name}", {sent}).',
        "Normally the one you would type into that page yourself.",
    ])


def _explain_minted(
    name: str, value: str, graph, steps: list[int], step: int | None,
    uses: list[tuple[int, str]],
) -> str:
    """What to put in a variable for a value the page minted.

    This is the one that needs explaining. A password is self-evident; an
    identifier a page invented is not, and the obvious guesses about it are
    wrong in both directions -- it is neither a secret somebody issued you nor
    necessarily something you can replace with any old value.

    Which of those it is depends on how the page made it, and nothing in a HAR
    says which. A value hashed from your username and password identifies you,
    and only the real one reaches your data; a value picked at random identifies
    nothing until a request stores something under it. So the advice leads with
    where to find the real one, and offers generating a fresh one second.
    """
    where_to_find = [
        f"Where to find it. It is in this capture: select the request at step "
        f"{uses[0][0]} in request-tree and read {name} off it -- that is the one "
        "the capture itself used.",
        "Otherwise your browser has it. Sign in to the site, open the developer "
        "tools, and look under Storage: local storage, session storage, cookies, "
        "IndexedDB. A page that mints a value like this keeps it in one of those, "
        "which is why it never appears in a request you did not already make.",
    ]
    if step is not None and 0 <= step < len(steps):
        entry = graph.entries[steps[step]]
        maybe_any = (
            "Or generate one -- but only if it is random rather than derived. Some "
            "of these are computed from what you type, a hash of your username and "
            "password say, and then they identify you: a made-up one would reach a "
            "record that is not yours. Others are simply random, and then any value "
            f"works, because step {step + 1} ({entry.method} {entry.path}) is what "
            "tells the server the value exists at all, so a fresh one starts a "
            "fresh record.",
            f"If it is the random kind:  {_shape_hint(value)}",
        )
    else:
        maybe_any = (
            "No step in this chain establishes it, so a made-up value would name "
            "nothing: it has to be one the server already knows about.",
        )
    hosts = _listed([host for _, host in uses if host])
    return _wrap([
        f'"{name}" is a value your own browser produced, {_sent_at(uses)}'
        f"{' to ' + hosts if hosts else ''}. No server issued it and no response in "
        "the capture contains it, so there is nothing here for this script to "
        "re-extract.",
        *where_to_find,
        *maybe_any,
        "It is deliberately not written into this script: an identifier like this "
        "is usually enough on its own to read, and often to overwrite, the record "
        "it names.",
    ])


def input_notes(graph, steps: list[int], bindings: _Bindings) -> list[tuple[str, str]]:
    """``(variable, explanation)`` for everything the caller has to supply."""
    # Where each variable is used, so the explanation can point at the actual
    # requests rather than just the first one. A capture that signs in to two
    # CAS instances sends the same credentials to both, and saying so is the
    # difference between a useful note and a confusing one.
    uses: dict[str, list[tuple[int, str, str]]] = {}
    #: the other credential posted alongside, so a password names its username
    partners: dict[str, str] = {}
    for position, node in enumerate(steps):
        entry = graph.entries[node]
        posted = [_env_name(p["name"]) for p in entry.postParams if _is_credential(p["name"])]
        for param in entry.postParams:
            name = param["name"]
            if _is_credential(name):
                variable = _env_name(name)
                uses.setdefault(variable, []).append(
                    (position + 1, entry.host, _sign_in_page(entry))
                )
                other = [v for v in posted if v != variable]
                if other:
                    partners.setdefault(variable, other[0])

    notes: list[tuple[str, str]] = []
    seen: set[str] = set()
    for position, node in enumerate(steps):
        for param in graph.entries[node].postParams:
            name = param["name"]
            if not _is_credential(name):
                continue
            variable = _env_name(name)
            if variable in seen:
                continue
            seen.add(variable)
            notes.append((
                variable, _explain_credential(name, uses[variable], partners.get(variable))
            ))

    for variable, name, value, step in bindings.minted:
        if variable in seen:
            continue
        seen.add(variable)
        where = [
            (position + 1, graph.entries[node].host)
            for position, node in enumerate(steps)
            if value in (graph.entries[node].url or "")
            or value in (graph.entries[node].postText or "")
        ]
        notes.append((
            variable,
            _explain_minted(name, value, graph, steps, step, where or [(1, "")]),
        ))
    return notes


def credential_vars(graph: DependencyGraph, steps: list[int]) -> list[str]:
    """Environment variables the script needs, in the order they are first used."""
    found: list[str] = []
    for node in steps:
        for param in graph.entries[node].postParams:
            if _is_credential(param["name"]):
                variable = _env_name(param["name"])
                if variable not in found:
                    found.append(variable)
    return found


def _credentials_in(entry) -> dict[str, str]:
    """Credential value -> the environment variable it must be read from.

    For bodies that are not form-urlencoded. ``postParams`` is populated from
    JSON leaves as well as form fields, so the credential fields of a JSON login
    are known -- they just have to be swapped inside the raw body text, since
    there are no individual --data-urlencode flags to replace.
    """
    found: dict[str, str] = {}
    for param in entry.postParams:
        value = param.get("value") or ""
        if value and _is_credential(param.get("name") or ""):
            found[value] = _env_name(param["name"])
    return found


def _flags(
    entry,
    bindings: _Bindings,
    step: int,
    earlier_urls: dict[str, str] | None = None,
) -> list[str]:
    """curl flags for one request, one per list item.

    ``step`` is the human, 1-based step number, so the position used to decide
    which variables are in scope yet is one less. The URL itself is not among
    the flags: it is assigned to `URL_NN` just before, because it may be the
    live Location of an earlier step rather than anything from the capture.

    ``earlier_urls`` maps the captured URL of each earlier step to the variable
    holding the URL that step actually went to, so a header that repeats one --
    a Referer, nearly always -- repeats the live one.
    """
    position = step - 1
    earlier_urls = earlier_urls or {}
    flags = [
        "-sS",
        # Without this a gzipped response reaches the extractor as binary.
        "--compressed",
        "-w '%{http_code}'",
        f'-D "$WORK/step{step:02d}.headers"',
        f'-o "$WORK/step{step:02d}.body"',
        '-b "$JAR"',
        '-c "$JAR"',
        f"-X {entry.method}",
    ]

    for header in entry.reqHeaders:
        if (header.get("name") or "").lower() not in _KEEP:
            continue
        value = header.get("value", "")
        live = earlier_urls.get(har.normalize_url(value))
        if live:
            # The page this request came from, as it was this run: the captured
            # Referer carries that page's flow id or session id along with it.
            flags.append(f'-H "{header["name"]}: ${{{live}}}"')
            continue
        pair = f"{header['name']}: {value}"
        flags.append(f"-H {bindings.interpolate(pair, position=position)}")

    if entry.postParams and "urlencoded" in (entry.postMime or ""):
        for param in entry.postParams:
            name = param["name"]
            if _is_credential(name):
                # Never baked in. The browser scrubbed it on export anyway, so
                # the captured value is a placeholder; and where it did not, a
                # real password has no business sitting in a shareable file.
                variable = _env_name(name)
                flags.append(
                    f'--data-urlencode "{name}=${{{variable}:?set {variable}}}"'
                )
                continue
            pair = f"{name}={param['value']}"
            flags.append(
                f"--data-urlencode {bindings.interpolate(pair, position=position)}"
            )
    elif entry.postText:
        # A JSON login is just as much a login as a form one. Without this the
        # password is baked into a file the header says is safe to share, and the
        # RT_* variables the header asks for are never read.
        flags.append(
            "--data-raw "
            + bindings.interpolate(
                entry.postText, _credentials_in(entry), position=position
            )
        )
    elif entry.method in ("POST", "PUT", "PATCH"):
        # curl sends no Content-Length for a body-less POST, and servers that
        # require one answer 411. The browser sent "Content-Length: 0" here.
        flags.append("-H 'Content-Length: 0'")

    flags.append(f'"$URL_{step:02d}"')
    return flags


def _drop_unused_extractions(body: list[str]) -> list[str]:
    """Remove `grab` lines whose variable nothing reads any more.

    Following live redirects makes many extractions redundant -- the ticket a
    redirect carries arrives with the Location itself. Left in, they cost a
    request's worth of noise each, and when one fails it reports a missing
    value that no step actually needed.
    """
    text = "\n".join(body)
    twins = [
        match.group(1)
        for line in body
        if (match := re.match(r'^([A-Z][A-Z0-9_]*)="\$\(urlencode ', line))
    ]
    unused_twins = {name for name in twins if f"${{{name}}}" not in text}
    if unused_twins:
        body = [
            line for line in body
            if not any(line.startswith(f"{name}=") for name in unused_twins)
        ]
        text = "\n".join(body)
    kept: list[str] = []
    skip_echo: str | None = None
    for line in body:
        match = re.match(r'^([A-Z][A-Z0-9_]*)="\$\((?:grab|pick) ', line)
        if match:
            variable = match.group(1)
            uses = text.count(f"${{{variable}}}") - text.count(f'echo "  {variable}=${{{variable}}}"')
            if uses <= 0:
                skip_echo = variable
                continue
        if skip_echo and line == f'echo "  {skip_echo}=${{{skip_echo}}}"':
            skip_echo = None
            continue
        kept.append(line)
    return kept


def _note_values_sent_as_captured(script: str, graph, steps: list[int]) -> str:
    """Say, at the top, which session-looking values are still sent as captured.

    Some values cannot be traced to any response at all -- a device fingerprint
    computed by the page, say -- so there is nothing to re-extract and nothing to
    follow. They are sent as captured because there is no better answer, and the
    one thing worse than that is doing it silently. Fields are named, values are
    not.
    """
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    found: list[str] = []
    for position, node in enumerate(steps):
        for location, name, value, raw in token_candidates(graph.entries[node]):
            if _is_credential(name) or _is_fixed_value(value):
                continue
            if any(len(text) >= _MIN_SUBSTITUTION and text in code for text in (value, raw)):
                entry = f'step {position + 1}: {location} "{name}"'
                if entry not in found:
                    found.append(entry)
    if not found:
        return script
    note = [
        "#",
        f"# {len(found)} value(s) are sent as captured: nothing in the capture produced",
        "# them, and they are too long to be an identifier -- the data the request",
        "# exists to send, most likely. If one turns out to be specific to the",
        "# account that made the capture, the step sending it will carry that data:",
        "#",
        *(f"#     {item}" for item in found[:12]),
    ]
    if len(found) > 12:
        note.append(f"#     ... and {len(found) - 12} more")
    head, separator, rest = script.partition("\nset -uo pipefail")
    return head + "\n" + "\n".join(note) + separator + rest


def as_curl_script(
    graph: DependencyGraph,
    steps: list[int],
    target: int,
    chain: list[int] | None = None,
) -> str:
    """``steps`` is what the script runs, in capture order.

    That is the chain *plus* everything it mandatorily depends on, not the chain
    alone: a step often needs a token minted by a request that is not itself a
    step -- the page carrying the CSRF field, say -- and leaving it out means
    the script cannot extract that value and silently replays a stale one.
    """
    chain_set = set(chain if chain is not None else steps)
    bindings = _Bindings(graph, steps)
    bindings.note_untraced(graph, steps)
    dynamic = sum(len(v) for v in bindings.extractions.values())

    on_steps = set(steps)
    login = [s for s in graph.seeds if s.index in on_steps and s.is_auth]
    credentials = credential_vars(graph, steps)

    lines = [
        "#!/usr/bin/env bash",
        "# Generated by request-tree: the mandatory chain leading to",
        f"#   {_scrub(graph.entries[target].url)}",
        "#",
        "# Replay order matters: each step depends on cookies or tokens produced by",
        "# an earlier one. Cookies are carried automatically in a shared jar.",
    ]
    extra = len(steps) - len(chain_set)
    if extra > 0:
        lines.append(
            f"# {len(chain_set)} of these are the chain itself; the other {extra} are "
            "requests it"
        )
        lines.append("# depends on -- they set a cookie or mint a token a step below reuses.")

    if not login and len(steps) > 1:
        # Without this the first sign of trouble is a pile of extraction
        # warnings several steps later, which says nothing about the cause.
        lines += [
            "#",
            "# ---------------------------------------------------------------------",
            "# WARNING: this chain contains no login.",
            "#",
            "# It begins from a session that was already authenticated when the",
            "# capture was taken, so there is nothing here that can authenticate a",
            "# fresh run. Expect the server to redirect to its login page and every",
            "# value below to fail to re-extract.",
            "#",
            "# To get a chain that replays, capture the login itself: clear cookies",
            "# for the site first, then record from the sign-in page onwards.",
            "# ---------------------------------------------------------------------",
        ]

    minted = [variable for variable, _, _, _ in bindings.minted]
    #: Everything the caller must supply. Nothing in this list has a default, and
    #: the script refuses to start without it.
    inputs = credentials + minted

    if inputs:
        lines += [
            "#",
            f"# It needs {len(inputs)} value(s) from you, and carries none of them itself.",
            "# Credentials because the browser scrubbed them on export and a password has",
            "# no business in a file you might share; identifiers the page minted because",
            "# one of those is usually enough on its own to read the record it names.",
            "#",
            f"#     {' '.join(f'{name}=...' for name in inputs)} ./this-script.sh",
            "#",
            "# Run it without them and it explains each one and stops, having sent",
            "# nothing. See the `need` lines below for what goes in each.",
        ]

    if bindings.untraced:
        width = max(len(variable) for variable, _, _, _ in bindings.untraced)
        lines += [
            "#",
            f"# {len(bindings.untraced)} value(s) were computed by the page in the capturing",
            "# browser -- nothing in the capture produced them -- so they are not sent",
            "# as captured either. Each is empty unless you supply it:",
            "#",
            *(
                f'#     {variable.ljust(width)}   step {step + 1}, {location} "{name}"'
                for variable, name, location, step in bindings.untraced
            ),
            "#",
            "# Empty is what a browser with JavaScript turned off sends, which most sites",
            "# accept. If the step sending one fails, supply your own: it is in the",
            "# capture (select that request in request-tree), or in the page's form in",
            "# your browser's developer tools.",
        ]

    if dynamic:
        lines += [
            "#",
            f"# {dynamic} value(s) are re-extracted from each live response and passed on",
            "# in shell variables, so tickets and tokens are the ones the server just",
            "# issued rather than the stale ones from the capture.",
        ]
    elif not minted:
        lines.append("# No value in this chain could be traced to an earlier step's response.")

    lines += [
        "",
        # Deliberately not -e: a failing step should be reported and the run
        # continue, so you can see how far the chain actually gets.
        "set -uo pipefail",
        _WORKSPACE,
    ]
    if not login and len(steps) > 1:
        lines += [
            'echo >&2',
            'echo "WARNING: this chain contains no login; see the note at the top of this script." >&2',
            'echo >&2',
        ]
    if inputs:
        # Checked before the first request rather than halfway through a login
        # flow, or -- worse for a minted value -- after a store step has written
        # a record under an identifier nothing else in the run agrees about.
        notes = dict(input_notes(graph, steps, bindings))
        how = " ".join(f"{name}=..." for name in inputs)
        lines += ["", f"NEEDED={shlex.quote(how)}", _NEED]
        for variable in inputs:
            explanation = notes.get(variable, "no explanation available")
            lines.append(f"need {variable} {shlex.quote(explanation)}")
        lines.append(_NEED_EPILOGUE)

    lines += [_GRAB]

    position_of = {node: index for index, node in enumerate(steps)}
    #: captured URL (normalized) -> the variable holding where that step went
    earlier_urls: dict[str, str] = {}
    body: list[str] = []
    for step, node in enumerate(steps):
        entry = graph.entries[node]
        human = step + 1
        role = "" if node in chain_set else "  (dependency, not a step of the chain)"
        shown = f"{entry.method} {_scrub(entry.path)}"

        body.append(f"# --- step {human}/{len(steps)}: {shown}{role}")
        for later in steps[step + 1 :]:
            for edge in graph.edges_of(later).get(node, [])[:4]:
                body.append(f"#     provides: {_scrub(edge.why)}")
        if entry.aborted:
            body.append("#     NOTE: incompletely captured (status 0) in the original export")
        for note in bindings.external.get(step, []):
            body.append(f"#     NOTE: {_scrub(note)}")

        # Where this step goes. Reached by a redirect from a step this script
        # performs: wherever that step's live response says, as the browser did.
        # The same address as an earlier step -- a form posting back to its own
        # page: wherever that step actually went. Otherwise, the captured URL
        # with any re-extracted values swapped in.
        redirected_from = max(
            (
                position_of[parent]
                for parent, edges in graph.edges_of(node).items()
                if parent in position_of and any(e.kind == "redirect" for e in edges)
            ),
            default=None,
        )
        key = har.normalize_url(entry.url)
        if redirected_from is not None:
            source = redirected_from + 1
            body.append(
                f'URL_{human:02d}="$(location "$WORK/step{source:02d}" "$URL_{source:02d}")"'
                f"   # where step {source} redirected to"
            )
        elif key in earlier_urls:
            body.append(f'URL_{human:02d}="${{{earlier_urls[key]}}}"   # the page it posts back to')
        else:
            body.append(
                f"URL_{human:02d}={bindings.interpolate(entry.url, position=step)}"
            )

        # One flag per line: captured tokens are routinely kilobytes long, so a
        # single-line curl would be unreadable and uneditable.
        flags = _flags(entry, bindings, human, earlier_urls)
        body.append(f'if [ -n "$URL_{human:02d}" ]; then')
        body.append("curl \\")
        body.extend(f"  {flag} \\" for flag in flags[:-1])
        body.append(
            f'  {flags[-1]} > "$WORK/step{human:02d}.code" '
            f'|| failed {human:02d} "$?"'
        )
        body.append(f"else nourl {human:02d}; fi")
        expected = entry.status if entry.status else "000"
        body.append(f"check {human:02d} {expected} {shlex.quote(shown)}")
        earlier_urls[key] = f"URL_{human:02d}"

        for variable, name, source, fallback in bindings.extractions.get(step, []):
            # A fixed value may stand in when the live response does not give it
            # up; a session-bound one never does -- it would only ever have
            # worked for whoever made the capture, and only that day.
            if variable in bindings.choices:
                # One option among several the page offers everyone; `pick`
                # only sends it if the live page still offers it.
                body.append(
                    f'{variable}="$(pick "$WORK/step{human:02d}" {shlex.quote(name)} '
                    f'{shlex.quote(fallback)} {_env_name(name)})"   # the option chosen'
                    f" among several in the {source}"
                )
            else:
                kept = (
                    fallback
                    if _is_fixed_value(fallback) and not _SESSION_NAME.search(name)
                    else ""
                )
                body.append(
                    f'{variable}="$(grab "$WORK/step{human:02d}" {shlex.quote(name)} '
                    f'{shlex.quote(kept)} {_env_name(name)})"   # from the {source}'
                )
            body.append(f'echo "  {variable}=${{{variable}}}"')
            if variable in bindings.encoded:
                twin = bindings.encoded[variable]
                body.append(f'{twin}="$(urlencode "${{{variable}}}")"   # {name}, encoded')
        body.append("")

    body = _drop_unused_extractions(body)
    lines += body
    lines.append(_EPILOGUE)
    script = "\n".join(lines)
    return _note_values_sent_as_captured(script, graph, steps)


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
