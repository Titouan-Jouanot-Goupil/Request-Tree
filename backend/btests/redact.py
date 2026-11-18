"""Obfuscation for the transcript.

The output of this suite is meant to be read, pasted into a chat, and reviewed.
Everything it touches is a live secret: the password typed at the prompt, the
password the browser failed to scrub out of the capture, session cookies, CAS
tickets, SAML assertions, and the extracted tokens the generated script echoes
to its own stdout.

Secrets are not simply cut out. They become ``<kind:length:hash>``, so a reader
can still answer the question that matters when a replay goes wrong -- *is the
ticket extracted at step 14 the one sent at step 15?* -- without ever seeing the
value. The hash is salted with a value generated for this run alone, so a
transcript cannot be correlated with another run, nor used to confirm a guess at
the secret behind it.

Four layers, cheapest and most certain first:

1. literals registered by the caller (the typed credentials, and the ones in the
   capture itself),
2. values of parameters known to carry secrets, wherever they appear,
3. cookie values,
4. anything that looks like a token by the same entropy test the engine uses.

Then :func:`Redactor.audit` re-reads the finished text looking for any registered
literal that survived. That check failing is a failure of this harness, and is
reported as one -- it is the only guarantee worth having here.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets

from app.provenance import MIN_TOKEN_ENTROPY, entropy

#: Parameters whose value is a secret whatever it looks like. Matched as whole
#: words, case-insensitively, so `session_DataOp` and `SESSIONID` both hit. The
#: list is a superset of what any one capture needs: a name that never appears
#: costs nothing.
SECRET_PARAMS = (
    "ticket",
    "st",
    "tgt",
    "samlresponse",
    "samlrequest",
    "relaystate",
    "execution",
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "code",
    "code_verifier",
    "client_secret",
    "csrf_token",
    "csrfmiddlewaretoken",
    "authenticity_token",
    "auth",
    "authorization",
    "password",
    "passwd",
    "pwd",
    "secret",
    "otp",
    "assertion",
)

#: Prefixes that cover families of generated names -- `session_*`,
#: `sessionIdentification_*`, `_shib_idp_*` and friends.
SECRET_PREFIXES = ("session", "sessionidentification", "_shib_idp", "shib_", "jsession")

#: Below this a value is too short to be a meaningful secret, and redacting it
#: would turn readable text into noise. Shorter secrets still get caught by
#: layer 1 when they are registered literals.
MIN_LENGTH = 12

_NAME = "|".join(sorted(map(re.escape, SECRET_PARAMS), key=len, reverse=True))

#: `name=value` in a URL query, a form body or a JSON object. The lookbehind
#: matters: without it `host=` matches the `st` in the list and the hostname
#: disappears, which is exactly the information a reader needs to follow a step.
_ASSIGNED = re.compile(
    rf"""(?<![\w-])
         (?P<name>(?:{_NAME})|\w*(?:{"|".join(SECRET_PREFIXES)})\w*)
         (?P<sep>"?\s*[=:]\s*"?)
         (?P<value>[^&;"'\s<>]{{{MIN_LENGTH},}})""",
    re.I | re.X,
)

#: Secrets short enough to slip under MIN_LENGTH. Moodle's `sesskey` is ten
#: characters and is the whole of what its web services check, so it is a
#: session credential like any cookie.
SHORT_SECRET_PARAMS = ("sesskey",)
SHORT_MIN_LENGTH = 6

_SHORT_ASSIGNED = re.compile(
    rf"""(?<![\w-])
         (?P<name>{"|".join(map(re.escape, SHORT_SECRET_PARAMS))})
         (?P<sep>"?\s*[=:]\s*"?)
         (?P<value>[^&;"'\s<>]{{{SHORT_MIN_LENGTH},}})""",
    re.I | re.X,
)

#: Cookie headers, where several pairs share one line.
_COOKIE_LINE = re.compile(r"(?im)^(?P<head>(?:set-)?cookie:\s*)(?P<rest>.+)$")
_COOKIE_PAIR = re.compile(r"(?P<name>[\w.-]+)=(?P<value>[^;,\s]{%d,})" % MIN_LENGTH)

#: A bare opaque run, for secrets that reach the transcript with no name
#: attached: a bearer token on its own line, an assertion inside a body.
#:
#: `/`, `.` and `=` are deliberately outside the class. With them, the pattern
#: swallows whole URLs and paths -- `cas.example.org/cas/login` is long and
#: mixed-case and passes any entropy test -- and a transcript that cannot tell
#: you which URL a step hit is useless.
_BARE = re.compile(r"[A-Za-z0-9+_~%-]{20,}")

#: Word boundaries inside an identifier: an all-caps run, a Capitalised word, a
#: lowercase run, a number.
_CHUNK = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|[0-9]+")


def _identifier_like(value: str) -> bool:
    """Is this a field name rather than a value?

    `sessionIdentification_118` is a name the reader needs to see -- it is what
    the script says it could not extract. `PHNhbWwycDpSZXNwb25zZQ` is an
    assertion. Both are long and mixed-case, so entropy cannot separate them,
    but an identifier breaks cleanly into words of three characters or more and
    random data does not.
    """
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        return False
    chunks = _CHUNK.findall(value)
    if "".join(chunks) != value.replace("_", ""):
        return False
    return all(len(chunk) >= 3 for chunk in chunks)


#: Last resort, so it has to be conservative. Requiring both a letter and a digit
#: is the first filter -- tickets, UUIDs, hex digests and base64 all carry
#: digits, while `shib_idp_session`, `ASPSESSIONIDQATCRCAS` and
#: `GEDcellsouscategorie` do not, and those are names worth showing. Named
#: secrets are already gone by this point; this only catches unnamed ones.
def _looks_like_a_token(value: str) -> bool:
    has_digit = any(character.isdigit() for character in value)
    has_letter = any(character.isalpha() for character in value)
    if not (has_digit and has_letter):
        return False
    if _identifier_like(value):
        return False
    return entropy(value) >= MIN_TOKEN_ENTROPY


class Redactor:
    """Rewrites text so that no secret survives it."""

    def __init__(self, *, enabled: bool = True):
        self.enabled = enabled
        # Per-run, so the same secret reads consistently inside one transcript
        # and not at all across two.
        self._salt = secrets.token_bytes(16)
        self._literals: dict[str, str] = {}
        self._kinds: dict[str, str] = {}
        self._kept: list[str] = []
        self.hits = 0

    # -- registration ----------------------------------------------------

    def literal(self, value: str, kind: str = "secret") -> str:
        """Register an exact string to remove, and return its placeholder.

        Used for the values this suite knows for certain are secret: what the
        user typed, and what the capture recorded in its credential fields.
        """
        value = (value or "").strip()
        if len(value) < 3:
            return self.tag(value, kind)
        self._literals[value] = self.tag(value, kind)
        self._kinds[value] = kind
        return self._literals[value]

    def keep(self, value: str) -> None:
        """Never touch this string.

        The entropy layer is a guess, and it guesses wrong on long structured
        values that are not secrets at all -- a kernel version, an image tag. A
        caller that knows a value is safe says so here rather than the layer
        being loosened for everyone. Registered secrets are removed before this
        takes effect, so a kept value cannot shelter one.
        """
        value = (value or "").strip()
        if len(value) >= 8:
            self._kept.append(value)

    def tag(self, value: str, kind: str = "val") -> str:
        """The placeholder a value is shown as."""
        if not self.enabled:
            return value
        digest = hashlib.blake2s(
            (value or "").encode("utf-8", "replace"), key=self._salt, digest_size=2
        ).hexdigest()
        return f"<{kind}:{len(value or '')}:{digest}>"

    # -- rewriting -------------------------------------------------------

    def __call__(self, text: str) -> str:
        return self.text(text)

    def text(self, text: str) -> str:
        if not self.enabled or not text:
            return text or ""

        for literal in sorted(self._literals, key=len, reverse=True):
            if literal in text:
                self.hits += text.count(literal)
                text = text.replace(literal, self._literals[literal])

        # Park the known-safe values somewhere the patterns cannot reach, and put
        # them back once the guessing is over.
        parked = []
        for index, literal in enumerate(sorted(self._kept, key=len, reverse=True)):
            if literal in text:
                token = f"\x00{index}\x00"
                text = text.replace(literal, token)
                parked.append((token, literal))

        text = _COOKIE_LINE.sub(self._cookie_line, text)
        text = _ASSIGNED.sub(self._assigned, text)
        text = _SHORT_ASSIGNED.sub(self._assigned, text)
        text = _BARE.sub(self._bare, text)

        for token, literal in parked:
            text = text.replace(token, literal)
        return text

    def _assigned(self, match: re.Match[str]) -> str:
        value = match.group("value")
        if value.startswith("<") or "${" in value:
            return match.group(0)
        self.hits += 1
        kind = "pw" if re.search(r"pass|pwd|secret", match.group("name"), re.I) else "tok"
        return f"{match.group('name')}{match.group('sep')}{self.tag(value, kind)}"

    def _cookie_line(self, match: re.Match[str]) -> str:
        def one(pair: re.Match[str]) -> str:
            self.hits += 1
            return f"{pair.group('name')}={self.tag(pair.group('value'), 'cookie')}"

        return match.group("head") + _COOKIE_PAIR.sub(one, match.group("rest"))

    def _bare(self, match: re.Match[str]) -> str:
        value = match.group(0)
        if not _looks_like_a_token(value):
            return value
        self.hits += 1
        return self.tag(value, "tok")

    # -- the guarantee ---------------------------------------------------

    def audit(self, text: str) -> list[str]:
        """Registered literals still present in ``text``.

        A non-empty result means this module failed at the one job it has, so the
        runner treats it as a failure of the harness rather than of the code
        under test.
        """
        return [
            f"{kind} of {len(value)} chars"
            for value, kind in self._kinds.items()
            if value in text
        ]


def redactor_from_env() -> Redactor:
    """Honour ``RT_NO_REDACT=1``, for debugging the redactor itself."""
    return Redactor(enabled=os.environ.get("RT_NO_REDACT", "") not in ("1", "true"))
