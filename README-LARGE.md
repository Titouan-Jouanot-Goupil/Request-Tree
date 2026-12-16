# request-tree

<img src="frontend/public/favicon.svg" width="40" align="left" hspace="12" alt="">

Upload a `.har` from your browser's network inspector, click any request, and see
**the chain of requests that had to happen first** — from the POST where
credentials were submitted, through the redirects and `Set-Cookie` grants and
token hand-offs, to the request you care about.

A browser's Network panel gives you a flat list of hundreds of requests. This
turns that list into a dependency graph and highlights the minimal path.

```
#166 POST cas.example.org/cas/login        ← credentials submitted
  └ token "ticket" from response header → #167
  └ redirect HTTP 302                    → #168
  └ cookie Set-Cookie shib_idp_session   → #177
  └ token "SAMLResponse" from body       → #178 POST Login.aspx
  └ redirect + token "token"             → #305 GET Agenda.asp   ← selected
```

13 steps out of 356 requests, each annotated with *why* it is mandatory. The
chain can then be exported as a `.har`, or as a curl script that replays it with
fresh tickets and tokens.

## Contents

- [Technologies](#technologies)
- [How to run](#how-to-run)
- [Admins and sign-in](#admins-and-sign-in)
- [Environment variables](#environment-variables)
- [Behind a reverse proxy](#behind-a-reverse-proxy)
- [Docker Swarm](#docker-swarm)
- [Using the app](#using-the-app)
- [Replay scripts](#replay-scripts)
- [How it decides what is mandatory](#how-it-decides-what-is-mandatory)
- [Tests](#tests)
- [Tests métiers](#tests-métiers)
- [Project layout](#project-layout)
- [Troubleshooting](#troubleshooting)

## Technologies

| Category | Technology | Why |
|---|---|---|
| Backend | Python 3.12, FastAPI 0.115, uvicorn 0.34 | Analysis is stdlib-only Python; FastAPI serves the API and the built frontend on one port |
| Frontend | React 18, TypeScript 5, Vite 6 | Single-page app, built once at image build time |
| Graph view | React Flow (`@xyflow/react` 12) | Pan, zoom and minimap; node and label positions come from the server |
| Storage | Files on a named Docker volume | One directory per uploaded capture; no database |
| Packaging | Multi-stage Dockerfile, Docker Compose | One image; the compose file is also a valid swarm stack |
| Tests | pytest, httpx; `backend/btests` | Unit tests on synthetic fixtures; acceptance tests on real captures |

There is no nginx in this project by design: put your own reverse proxy in front
of it.

## How to run

The `Makefile` wraps every command in this section; `make` lists them.

| target | does |
| --- | --- |
| `make install` | creates `.venv` with the backend and test dependencies, installs the frontend packages |
| `make dev` | the whole app in Docker, rebuilt, on <http://localhost:8080> |
| `make dev-backend` / `make dev-frontend` | the two parts separately, with reload (run each in its own terminal) |
| `make prod` | creates `.env` from `.env.example` if there is none, then starts the prod stack in the background |
| `make prod-down` / `make prod-logs` | stop it (captures stay on the volume) / follow its logs |
| `make admin NAME=alice` / `make admin-list` | create an admin in the running prod container (asks for the password) / list the admins |
| `make test` | pytest and the TypeScript typecheck |
| `make test-metiers` | the tests métiers against the production image; asks for credentials, always takes its stack down afterwards. `ONLY=notes` runs one case |
| `make test-metiers-offline` | the same without the live replays: analysis and scripts only, no credentials, no network to the sites |

### Dev

```bash
docker compose up --build
```

Create an admin, then open <http://localhost:8080>, sign in and drop in a `.har`:

```bash
docker compose exec request-tree python -m app.admin_cli create alice
```

Or run the two parts separately, with Vite proxying `/api` to the backend:

```bash
python -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
cd backend && ../.venv/bin/python -m uvicorn app.main:app --reload --port 8080
```

```bash
cd frontend && npm install && npm run dev
```

Outside Docker, `DATA_DIR` defaults to `/data`; point it at a writable folder for
both the server and the admin command, e.g.
`DATA_DIR=../tmp/data ../.venv/bin/python -m app.admin_cli create alice`.

### Prod

```bash
cp .env.example .env
docker compose -f compose.yml -f compose.prod.yml up -d --build
docker compose -f compose.yml -f compose.prod.yml exec request-tree python -m app.admin_cli create alice
```

`compose.prod.yml` only adds `restart: always`. Edit `.env` to change the
port, the upload limit or the sub-path; see [Environment variables](#environment-variables).

### Test

```bash
.venv/bin/pip install pytest httpx
cd backend && ../.venv/bin/python -m pytest
```

`pytest` and `httpx` are test-only, so they are not in `backend/requirements.txt`.
End-to-end tests are described in [Tests métiers](#tests-métiers).

### Uploading a capture needs no rebuild and no restart

The image contains code only; captures are runtime data. Uploading posts to the
running container, which parses the file and writes it to the `sessions` volume.
Nothing is rebuilt, nothing restarts, and the page does not reload. Captures stay
listed across restarts and redeploys because they live on the volume. You only
rebuild when the source code changes.

## Admins and sign-in

Nobody can use the app without signing in, and only admins can sign in. There
is no sign-up page and no HTTP route that creates an account: admins are made
from the command line inside the running container, which writes to the same
`sessions` volume the server reads. The password is asked at the terminal, so it
never lands in the command line or the shell history.

```bash
docker compose exec request-tree python -m app.admin_cli create alice   # new admin
docker compose exec request-tree python -m app.admin_cli passwd alice   # change a password
docker compose exec request-tree python -m app.admin_cli delete alice   # remove; signs them out everywhere
docker compose exec request-tree python -m app.admin_cli list
```

With the prod override add `-f compose.yml -f compose.prod.yml` after
`docker compose`, or use `make admin NAME=alice`. In a swarm, `docker compose exec`
does not reach the service; exec into its container instead:

```bash
docker exec -it $(docker ps -qf name=request-tree_request-tree) python -m app.admin_cli create alice
```

For scripts, `--password-stdin` reads the password from stdin instead of asking.
Passwords are at least 10 characters.

How it works:

- `/data/admins.json` holds each admin's username and scrypt hash (file mode 600);
  no password is stored.
- Signing in sets an HttpOnly, `SameSite=Strict` cookie signed with
  `/data/.secret_key`, created on first use. Deleting that file signs everyone out.
- Every request re-checks that the user is still an admin, so `delete` takes
  effect immediately.
- Everything under `/api/` needs the cookie, including `/api/diagnostics` and the
  OpenAPI docs at `/api/docs`, except `/api/health` (used by the container
  healthcheck) and the sign-in route. The page itself loads without it, but shows
  only the sign-in form.
- A wrong username and a wrong password get the same answer and take the same
  time, so the form does not reveal which admins exist. Failed attempts are
  logged with the username tried. There is no lockout after repeated failures.

## Environment variables

Copy `.env.example` to `.env`. Everything is read at container start, so a change
needs a restart, never a rebuild.

| Variable | Default | Meaning |
|---|---|---|
| `PUBLISH_PORT` | `8080` | Host port to publish on. The container always listens on 8080. Compose only. |
| `PUBLISH_HOST` | `127.0.0.1` | Host interface to publish on. `127.0.0.1` keeps it reachable only through your proxy. Compose only. |
| `BASE_PATH` | *(empty)* | Sub-path the app is served under. See below. |
| `MAX_UPLOAD_MB` | `256` | Largest capture accepted. A rich session is easily 50–100 MB. |
| `SESSION_RETENTION_DAYS` | `30` | Captures older than this are deleted at startup. `0` keeps them forever. |
| `BODY_PREVIEW_KB` | `64` | How much of each response body is stored for the inspector. |
| `TOKEN_LOOKBACK` | `500` | How many requests back to search for the response that produced a value. |
| `MAX_BODY_SCAN` | `4000000` | Largest response body scanned for token provenance, in bytes. |
| `MAX_POST_TEXT` | `262144` | Largest request body kept verbatim, in bytes. |
| `AUTH_SESSION_HOURS` | `12` | How long an admin stays signed in. |
| `AUTH_COOKIE_SECURE` | `false` | `true` when the site is served over HTTPS: the browser then never sends the sign-in cookie over plain http. Leave `false` for `http://localhost`, or signing in silently fails. |
| `RT_TIMEOUT` | `300` | Seconds a single replay may take in the tests métiers. `compose.test.yml` only. |

Read by the image but not meant to be set in `.env`: `DATA_DIR` (`/data`, where
captures are stored), `STATIC_DIR` (`/srv/static`, the built frontend) and
`BUILD_ID` (overrides the build fingerprint, which is otherwise a hash of the
server sources and bundle).

**`BASE_PATH`.** Set it when a reverse proxy forwards a sub-path *without*
stripping it. nginx does that when `proxy_pass` has no trailing URI, so
`BASE_PATH` must then match the `location` block. With a trailing slash on
`proxy_pass`, nginx strips the prefix and `BASE_PATH` must stay empty. Full
example in [Behind a reverse proxy](#behind-a-reverse-proxy).

**The analysis limits.** The defaults suit captures of a few thousand requests;
raising them costs analysis time and memory, not correctness. `TOKEN_LOOKBACK`
was measured on a real SSO capture: the median distance between a value and the
response that produced it is 1, the 99th percentile 161, so 500 is generous.

**`MAX_POST_TEXT`** is different from the other limits: it is not about display
but about what a replay script sends. A truncated request body is an invalid
request, not a smaller one — a 16 KB JSON payload cut at 4000 characters once
made a replay step answer 400. Raise it only if you replay requests with larger
payloads.

**Credentials for the tests métiers** (`RT_USERNAME`, `RT_PASSWORD`) are read by
`compose.test.yml` but deliberately left out of `.env.example`: the suite prompts
for them at the terminal, so they never sit in a file. Setting them in `.env`
works for an unattended run, at the price of storing them on disk.

## Behind a reverse proxy

nginx forwards the original path untouched when `proxy_pass` has no trailing URI,
so the app has to answer under the prefix itself:

```nginx
location /reverse {
    proxy_pass http://127.0.0.1:8081;
    client_max_body_size 256m;   # captures are large; match MAX_UPLOAD_MB
}
```

```ini
# .env
PUBLISH_PORT=8081
BASE_PATH=/reverse
```

The bundle is built with relative asset URLs and told where it lives by a
`<base>` tag the server injects into the page, so **one image serves any
sub-path**. With a prefix configured, the root deliberately 404s rather than
half-working, so a mismatched proxy fails loudly.

## Docker Swarm

`compose.yml` is swarm-safe: no `container_name`, no `depends_on`, no bind
mounts. Swarm restarts the service through its `deploy.restart_policy`, and so does
recent Docker Compose. `compose.prod.yml` repeats it as `restart: always` for older
Compose versions that ignore `deploy:`; the two must agree, or Compose warns.
Build first — `docker stack deploy` ignores `build:` and uses `image:`:

```bash
docker compose build
docker stack deploy -c compose.yml request-tree
```

For a multi-node swarm, push `request-tree:latest` to a registry your nodes can
reach. `replicas: 1` is deliberate: the volume is node-local, so a second replica
would not see the same captures.

`compose.yml` pins `build.target: runtime`, because the Dockerfile has a third
stage after it (the tests métiers runner) and a plain build would otherwise tag
that one.

## Using the app

### Finding requests

The filter box matches the URL. Prefix a term with a field to look anywhere else
— terms are ANDed, matching is case-insensitive substring, `-` negates, and
values with spaces can be quoted. The `?` button lists every field.

```
cookie-value:1mr0vx2gld      every request carrying that session cookie
body-field:SAMLResponse      requests posting a SAML assertion
set-cookie:shib_idp_session  the response that minted the IdP session
status:3xx method:POST       redirecting form submissions
-host:cdn.example.com        everything except the CDN
```

Fields: `url`, `host`, `path`, `method`, `status` (`404` or `3xx`), `type`,
`mime`, `cookie[-name|-value]`, `set-cookie`, `header[-name|-value]`,
`resp-header`, `query[-name|-value]`, `body`, `body-field`, `body-value`,
`response-body`, and `text` for all of them at once.

`response-body:` searches what the server sent back and `body:` what the request
posted, both on any run of characters — paste a token or a fragment of HTML and
find which response first mentioned it.

**Matches are highlighted wherever they are.** In the request list the matching
text is highlighted in place; when the hit is somewhere the list can't show — a
cookie value, a form field, a response body — the row gets a badge naming that
field. In the Request tab every hit is highlighted across the URL, query string,
headers, cookies, body fields and response body, and the body scrolls to the
first one.

**‹ › jump between hits.** The arrows beside the search box (or Enter and
Shift+Enter in it) move to the next or previous highlighted occurrence in the
open request; past the last one they open the next matching request, and they
wrap at the end of the list. The counter reads `2/5 · req 3/12`. On a phone the
arrows also sit at the top of the Request tab.

URL-only filtering happens in the browser and stays instant; field queries reach
into headers, cookies and bodies, so the API resolves them.

### Getting around

Clicking a node in the tree selects it and re-roots the view on that request.
**← Back** (or `Alt+Left`) returns to the previous selection.

The **Guide** button explains, in the app itself: how to take a capture that
isn't missing half the flow, how to read the tree (including what `cookie +1`
means), what each export contains, the values a replay script asks for, the
search syntax, and how to check which build is running.

### Exporting what you found

- **Export chain .har** — just the numbered steps.
- **Export tree .har** — the chain plus everything it mandatorily depends on.
- **Export .har** on the Tree tab — whatever the tree shows, honouring the
  *mandatory only* and *include assets* toggles.

Entries are copied verbatim and kept in capture order, so an export reopens in
this tool, in a browser's network panel, or in any HAR viewer; re-importing one
reproduces the same chain.

### Passwords left in a capture

Browsers usually scrub password fields when they export a `.har`, but not
always. When a capture holds what looks like a real password — a password field
that isn't a placeholder, or `Authorization: Basic` — a red banner names each
request and field, and never shows the value. Captures uploaded before this
check get it the first time they are opened. Replay scripts never carry the
password; `.har` exports do, since they copy requests as they are. If it is a
password you still use, change it, and the capture is harmless after that.

### On a phone

Below 760 px the two-pane layout cannot work — the left pane alone needs 380 px —
so the app shows one pane at a time with a **Requests / Details** switcher, and
picking a request moves to the detail side. Rows get taller for touch, the
waterfall bar and size column give way to the URL, the minimap is hidden, and the
guide opens full-screen.

The breakpoint lives in `frontend/src/useMedia.ts` and `styles.css`. The switcher
and the row height read it from the hook, because the timeline positions every
row itself and the windowing maths has to agree with the CSS.

### Checking which build you are running

Every instance analyses a tiny capture it carries internally, on startup and on
`/api/health`, and reports whether the answers match what current code gives. A
stale image fails that check, says so in a red banner, and logs an error.
`/api/health` needs no sign-in; `/api/diagnostics` does, so call it from the
browser while signed in (open the address in a tab), or pass the `rt_session`
cookie to curl.

```bash
curl -s localhost:8080/api/health
# {"status":"ok","sessions":1,"build":"eace5a4f2406","selfTestOk":true,"failedChecks":[]}
```

To compare two instances that disagree about the same capture:

```bash
curl -s "localhost:8080/api/diagnostics?target=305"
```

A different `build` means different code; a different `sourceSha` means they are
not analysing the same file; identical values with different chain lengths would
be a real bug.

## Replay scripts

**Copy as curl script** / **Download .sh** emits the chain as ordered `curl`
calls sharing a cookie jar. A script made from your capture is meant to work for
someone else, and next month: **nothing tied to the capturing session is written
into it** — no session id, flow id, ticket, CSRF token or SAML message, not even
as a fallback or in a comment.

- **Redirects are followed live.** A step the browser reached through a redirect
  goes wherever the live response's `Location` says, so a `;jsessionid=…` or a
  flow id like `?execution=…` is the one this server issued this time. A form
  posting back to its own page, and a `Referer` naming an earlier page, reuse the
  URL that earlier step really went to.
- **Values are re-extracted** from the live responses into shell variables:

  ```bash
  TICKET="$(grab "$WORK/step07" ticket '' RT_TICKET)"
  ```

  The empty argument is the fallback: a session-bound value has none. If one
  can't be read from the live response, the script says so, sends nothing in its
  place, and names the variable (`RT_TICKET` here) to supply one by hand. Only
  fixed values — a URL, a name the site chose such as `SAMLv2ProviderConfiguration`
  — fall back to the captured one, since they are the same for everyone.

  A value read from a query string is decoded (`next=https%3A%2F%2F…` becomes a
  URL), and where a request carried it encoded inside another URL, the script
  re-encodes it there. A value read from an HTML attribute has its entities
  decoded (`&amp;` becomes `&`), and one read from JSON its `\/` escapes. A
  fixed value is only swapped into the requests that depend on it: a site's own
  address appears in nearly every request, and swapping it everywhere would
  rebuild pages that never depended on it.
- **Each request reads a value from its own source.** The same value can reach
  two requests by different routes — a SAML `RelayState` linked from a login page
  and also written into the IdP's form. Each request takes it from the response
  it actually depends on, not from whichever extraction came last.
- **An option chosen among several stays the one chosen.** A login page listing
  fifteen institutions has fifteen `idp=` links; reading the first would sign
  you in at somebody else's university. When the captured page offered several
  values for a name, the script carries the one picked in the capture — an
  option the page shows everyone, not a session value — and sends it only if
  the live page still offers it. Otherwise it lists what is offered and asks
  for one (`RT_IDP=...`), which also lets you pick another. Names that carry
  session state (`ticket`, `token`, `csrf`, `SAML…`, …) never count as choices.
- **A step whose URL comes out empty is skipped**, with a one-line message,
  rather than calling curl with a blank argument; the notes above it say which
  value could not be read.
- **Short ids are read live too.** An account or group number like `groupe=843`
  is too short to trace by value, so it is traced by name: to the earlier
  response that assigns it (`var IdGroupe = 843;`). The script reads it from
  there and puts it back only into that parameter.
- **What nothing produced is not replayed.** A value no response in the capture
  holds — a fingerprint the page computed in your browser, say — is sent empty
  unless you supply it (`RT_DEVICEFINGERPRINT=...`); empty is what a browser
  with JavaScript off sends. The header lists these. Only a value too long to
  be an identifier (over 256 characters) is sent as captured: that is the data
  the request exists to send, and the header says so.

The script runs the chain **and the requests it depends on**: a step often spends
a token minted by a request that isn't itself a step. Each step checks its status
against the captured one and reports divergence where it happens. A variable is
only used from the step after the one that sets it.

### Values the script asks for

A script carries no secrets. Anything it needs from you is read from the
environment, with no default, and declared by a `need` line. Run it with nothing
set and it explains every value and stops, having sent nothing:

```
missing: RT_USERNAME
      the account name you sign in to cas.example.org with -- the sign-in
      form at https://cas.example.org/cas/login (field "username", sent at
      step 7). Normally the one you would type into that page yourself.

2 value(s) missing. Supply them on the command line:

    RT_USERNAME=... RT_PASSWORD=... ./request-tree-305.sh

Nothing has been sent yet.
```

- **Credentials** — `RT_USERNAME`, `RT_PASSWORD`, or whatever the login form
  calls its fields (`RT_EMAIL`, `RT_J_USERNAME`…), in form or JSON bodies.
  Browsers scrub them on export anyway.
- **Values the page minted itself** — a client-side session id, idempotency key
  or correlation id that no response contains. Often enough on its own to read
  someone's data, so the captured one is never written into the script. Find it
  in the capture (the inspector shows it) or in the browser's storage (cookies,
  local and session storage, IndexedDB). Generate a fresh one only if it is
  random rather than derived from your credentials; the script suggests a command
  matching the captured value's shape.

Values that are neither secret nor re-extractable, like a return URL passed
along the flow, stay inline as captured.

### Cleanup

Everything a script writes — the cookie jar, every saved response — goes into one
`request-tree-XXXXXXXX` directory under `$TMPDIR`, removed on exit, Ctrl-C or
`kill`. `SIGKILL` cannot be trapped, so each run first sweeps leftovers of
earlier runs (its own, untouched for an hour). `KEEP_RESPONSES=1` keeps them for
debugging. `rm` does not overwrite; run with `TMPDIR=/dev/shm` to keep the
workspace in RAM.

**If the chain contains no login, the script says so at the top.** A capture
taken while already signed in has nothing that can authenticate a fresh run. The
fix is in the capture: clear the site's cookies and record the sign-in too.

## How it decides what is mandatory

Nothing in the engine knows what CAS, SAML or OAuth are. It tracks **where each
value came from**: a request carrying a value that only exists because an earlier
response emitted it depends on that response, whatever the protocol is called.

| Edge | Mandatory | Signal |
|---|---|---|
| `redirect` | yes | an earlier 3xx whose `Location` resolves to this URL |
| `token` | yes | a high-entropy value this request sends appears in an earlier response's body or headers |
| `cookie` | yes | this request sends a `name=value` an earlier response `Set-Cookie`'d |
| `client-value` | yes | this request and an earlier one send the same distinctive value, and no response produced it: the page minted it |
| `initiator` | yes | Chrome's `_initiator` records what triggered the request |
| `form-post` | yes | the POST target matches a `<form action>` in an earlier page |
| `cookie-name` | yes | same cookie name, value since rotated |
| `referer` | no | the `Referer` resolves to an earlier request's URL |
| `body-link` | no | this URL appears verbatim in an earlier response body |

Values are traced from query strings (read from the URL when an exporter omits
`queryString`), URL fragments (OAuth implicit flows), form and JSON request
bodies, and the `Authorization` / `X-CSRF-Token` / `X-Api-Key` family of headers.
Credentials are never treated as `client-value`.

Short identifiers (2–9 characters with a digit, like a group number) are too
generic to trace by value, so a `token` edge is drawn for them only to an
earlier response that assigns exactly that value to a related name — one
sharing a stem of four letters or more (`groupe` ← `var IdGroupe = 843;`).

Covered by fixtures for five unrelated topologies — CAS/SAML, OAuth2 + PKCE with
a JWT bearer and no cookies, form login with CSRF and a session cookie, no auth
at all, and a Chrome export — plus two real captures in the tests métiers.

### Design notes

**The chain is not a shortest path.** A long-lived session cookie creates one
mandatory edge from an early request straight to a late one; shortest-path takes
that shortcut and hides the login flow (on a real capture, 13 hops became 2). The
chain walks the strongest **proximate** cause at each step instead.

**The chain follows the sign-in.** A redirect outranks the token edge that leads
back to the credential POST, and the redirect's branch often dead-ends. When a
branch still leads to a sign-in it is preferred outright; rank decides only
between equals.

**URLs are compared normalized.** A trailing bare `?` does not survive
`urlsplit`/`urlunsplit`, and whether `urljoin` keeps it changed between Python
releases — so the same capture once gave a 10-node tree under Python 3.12 and a
28-node one under 3.14. All comparison goes through `har.normalize_url`.

**Labels are placed by the server's layout.** Each row gap is sized for the
labels that belong in it, so labels never cover each other or a node.

**Missing data degrades, never fails.** Without response bodies, values cannot be
traced to their producer and the UI says so; without `Referer`, navigation links
disappear. Redirects and cookies always survive.

## Tests

```bash
cd backend && ../.venv/bin/python -m pytest                       # everything
cd backend && ../.venv/bin/python -m pytest tests/test_replay.py  # one file
cd backend && ../.venv/bin/python -m pytest tests/test_replay.py::test_credentials_are_lifted_out_of_a_json_body
cd frontend && npm run typecheck
```

The suite runs on synthetic fixtures in `backend/tests/fixtures/` (regenerated by
`tests/make_fixtures.py`). `test_real_capture.py` additionally runs against the
CAS capture in `captures/`, found by host, and skips when it is absent — captures
are never committed, since they can contain live credentials.

Command-line analysis, without the UI:

```bash
cd backend && ../.venv/bin/python -m app.analyze_cli ../captures/<name>.har --target-match /api/orders
```

## Tests métiers

Unit tests prove the pieces work. These prove the **product** works: they drive
the image that is about to ship, end to end, against a real capture — upload it,
build the tree for the request that matters, generate the replay script, ask for
credentials at the terminal, run it against the live site, and check that what
comes back is the page you wanted rather than a login form answering 200.

```bash
docker compose -f compose.test.yml build
docker compose -f compose.test.yml run --rm tests
docker compose -f compose.test.yml down -v
```

The server is `request-tree:latest` unmodified; the runner is a third Dockerfile
stage built `FROM` it, adding only curl and the harness. The only difference in how
the server starts: it first creates a throwaway admin (`btest`, set in
`compose.test.yml`) on its tmpfs, and the runner signs in as it. That admin never
reaches the production volume and is gone when the stack goes down. Production never runs
these. Captures go in `captures/` (see the README there); a case whose capture is
absent skips.

Before asking for a value, the runner shows what the script itself says
goes in it — the site, the sign-in page's address, the field, and which account a
password goes with — and the page the run is trying to reach. A capture can sign
in to several sites, so "password" alone is not enough.

Each account is asked for once a run: a later case that signs in at one of the
same sign-in hosts reuses what you typed, and says so in the transcript. A case
that signs in somewhere else asks again — a password is never sent to a site it
was not typed for. Nothing is kept after the run.

The output is one redacted transcript, written to be read and pasted: every call
with its status and timing, every check with the value found beside the value
expected, the chain, and the full replay log. Secrets become
`<kind:length:hash>`, salted per run, so you can tell that the ticket extracted
at step 14 is the one sent at step 15 without the value appearing. Credentials
are held in memory only; `/tmp` in both containers is a tmpfs.

| Exit code | Meaning |
|---|---|
| 0 | everything passed |
| 1 | a regression in this project — the offline stages analyse a stored capture, so they are deterministic |
| 2 | the live site no longer matches the capture, or this machine has no network, credentials or capture |
| 3 | the harness itself, including a redaction leak |

Offline, against a server you started yourself:

```bash
cd backend && ../.venv/bin/python -m btests --list
RT_ADMIN_USER=alice RT_ADMIN_PASSWORD=... RT_BASE_URL=http://127.0.0.1:8080 RT_CAPTURE_DIR=../captures ../.venv/bin/python -m btests --only agenda --no-credentials
```

`RT_ADMIN_USER` and `RT_ADMIN_PASSWORD` name an admin of that server; without them
the run stops at the sign-in with exit code 2.

| Case | Shape |
|---|---|
| `agenda` | CAS → Shibboleth SAML2 → ASP.NET, 16 hops, an HTML schedule page at the end (`schedule.har`) |
| `notes` | the same sign-in, then a second CAS hop to the grades page on another server (`notes.har`) |
| `moodle-todo` | CAS → SAML2 into Moodle (choosing the right institution), then the to-do list web-service call (`todo.har`) |
| `presences` | CAS straight into a Django portal, to the attendance summary (`presences.har`) |

Adding a case means dropping a `.har` into `captures/` and copying the nearest
file in `backend/btests/cases/`: the capture, the target, the expected tree and
the page markers are declarations in that one file. The counts a case asserts are
floors, not exact values — a re-capture of the same workflow took the agenda case
from 356 to 482 requests while every structural fact held.

## Project layout

```
backend/app/
  har.py           parsing and normalization (Firefox, Chrome, Charles, Fiddler…)
  provenance.py    what each request consumes and each response produces
  graph.py         edges, auth-seed detection, the chain, the required set, layout
  search.py        field-aware filtering
  store.py         persistence on the volume
  replay.py        export a chain as a curl script or a .har
  selftest.py      the self-check behind /api/health
  config.py        environment variables
  auth.py          admin accounts and the sign-in cookie
  admin_cli.py     create, passwd, delete, list admins (the only way to make one)
  analyze_cli.py   command-line analysis
  main.py          FastAPI app; serves the API and the built frontend
backend/btests/    tests métiers harness
  case.py          what a case declares; stages.py expands it
  redact.py        obfuscation, and the audit that proves it worked
  cases/           one file per workflow — the only site-specific code
backend/tests/     unit tests and synthetic fixtures
captures/          real captures (gitignored)
frontend/src/
  Gate.tsx                      shows the sign-in form until an admin is signed in
  App.tsx                       shell, selection history, phone pane switcher
  components/SignIn.tsx         the sign-in form
  useMedia.ts                   the phone breakpoint, for behaviour that depends on it
  components/Timeline.tsx       waterfall, windowed for large captures
  components/RequestTree.tsx    the DAG, via React Flow
  components/CriticalPath.tsx   the numbered chain with reasons, and the exports
  components/Inspector.tsx      headers, cookies, params, body
  components/Guide.tsx          the in-app explanations
  components/SessionBar.tsx     uploaded captures, with confirmed delete
Dockerfile         web build → runtime → tests métiers runner
compose.yml        the service (swarm-safe); compose.prod.yml adds restart
compose.test.yml   tests métiers: the production image plus the runner
```

## Troubleshooting

**Signing in says nothing went wrong but the form comes back.** The cookie was
refused: `AUTH_COOKIE_SECURE=true` on a site served over plain http. Set it to
`false`, or serve the site over HTTPS.

**`wrong username or password` for every account.** Check the admin exists in
*this* container's volume: `docker compose exec request-tree python -m app.admin_cli list`.
An admin created with `docker compose run` lands in a throwaway container, not in
the running one; use `exec`.

**`413 Request Entity Too Large` on upload.** That wording comes from nginx: raise
`client_max_body_size` in your proxy to match `MAX_UPLOAD_MB`. The app's own
limit answers `413 Content Too Large` instead.

**The tree differs between two instances.** Compare `/api/diagnostics` on both
(see [Checking which build you are running](#checking-which-build-you-are-running)).
If the build does not change after a rebuild, the container is not running the
image you built: `docker compose down -v && docker compose build --no-cache && docker compose up`.

**"Copy as curl script" is refused.** The browser blocks clipboard access outside
`https` or `localhost`; the button falls back to a legacy copy, and
**Download .sh** always works.

**A replay step reports `curl exited 56`.** The server closed TLS without a
close_notify, which OpenSSL 3 treats as an error. The step line says whether a
status and body arrived anyway; when they did, nothing is missing.

**The chain has no login.** The capture started from a signed-in session. Clear
the site's cookies, then capture from the sign-in page onwards — the Guide's
*Capturing a good .har* tab walks through it.
