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

13 steps out of 356 requests, each annotated with *why* it is mandatory.

## Run it

```bash
docker compose up --build
```

Then open <http://localhost:8080> and drop in a `.har`.

There is no nginx in this project by design — put your own reverse proxy in front
of port 8080.

Copy `.env.example` to `.env` first if you want to change the port, the upload
limit, or the sub-path. There is no nginx in this project by design — put your
own reverse proxy in front of it.

### Behind a reverse proxy

nginx forwards the original path untouched when `proxy_pass` has no trailing
URI, so the app has to answer under the prefix itself. Set `BASE_PATH` to match
the location block:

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

If you add a trailing slash (`proxy_pass http://127.0.0.1:8081/;`) nginx strips
the prefix instead, and `BASE_PATH` must be left empty.

The bundle is built with relative asset URLs and told where it lives by a
`<base>` tag the server injects into the shell, so **one image serves any
sub-path** — changing `BASE_PATH` needs a restart, never a rebuild. With a
prefix configured the root deliberately 404s rather than half-working, so a
mismatched proxy fails loudly.

### Checking which build you are running

Every instance checks itself on startup and on `/api/health`: it analyses a tiny
capture it carries internally and reports whether the answers match what current
code gives. A stale image fails that check, says so in a red banner in the UI,
and logs an error on startup.

```bash
curl -s localhost:8080/api/health
# {"status":"ok","sessions":1,"build":"eace5a4f2406","selfTestOk":true,"failedChecks":[]}
```

`selfTestOk: false` means the container is running older code than you think,
whatever its fingerprint says. For a side-by-side comparison of two instances:

```bash
curl -s "localhost:8080/api/diagnostics?target=305"
```

That reports the build, the self-check, and for every stored capture its name,
entry count, a hash of the uploaded bytes, and the chain it produces for that
target. Diffing the output of two instances is decisive: a different `build`
means different code, a different `sourceSha` means they are analysing different
files, and identical values with different `spine` lengths would be a real bug.

It is a hash of the server sources plus the built bundle, so it changes whenever
either does. If it does not change after a rebuild, the container is not running
the image you just built:

```bash
docker compose down -v
docker compose build --no-cache
docker compose up
```

`index.html` is served with `no-store`, so a cached shell can no longer pin an
old hashed bundle — but a proxy in front of port 8080 can still do it, and the
fingerprint is how you tell.

### Uploading a capture needs no rebuild and no restart

The image contains code only; captures are runtime data. Uploading posts to the
running container, which parses the file and writes it to the `sessions` volume.
Nothing is rebuilt, nothing restarts, and the page does not even reload. Captures
stay listed across restarts and redeploys because they live on the volume.

You only rebuild when the source code changes.

### Docker Swarm

The compose file is swarm-safe: no `container_name`, no `depends_on`, no bind
mounts, no top-level `restart:`. Build first — `docker stack deploy` ignores
`build:` and uses `image:`.

```bash
docker compose build
docker stack deploy -c docker-compose.yml request-tree
```

For a multi-node swarm, push `request-tree:latest` to a registry your nodes can
reach and reference it by that name. `replicas: 1` is deliberate: the volume is
node-local, so a second replica would not see the same captures.

| variable | default | meaning |
| --- | --- | --- |
| `MAX_UPLOAD_MB` | `256` | upload size ceiling |
| `SESSION_RETENTION_DAYS` | `30` | delete captures older than this; `0` keeps them forever |
| `BODY_PREVIEW_KB` | `64` | how much of each response body is kept for the UI |
| `TOKEN_LOOKBACK` | `500` | how many requests back to search for a value's producer |
| `DATA_DIR` | `/data` | where captures are stored |

## Finding requests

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
posted, both on any run of characters — paste a token or a fragment of HTML in
and find which response first mentioned it. `text:` searches everything at once
when you don't yet know where the value lives.

**Matches are highlighted wherever they are.** In the request list the matching
text is highlighted in place; when the hit is somewhere the list can't show — a
cookie value, a form field, a response body — the row gets a badge naming that
field, with the surrounding text on hover. In the Request tab every hit is
highlighted across the URL, query string, headers, cookies, body fields and the
response body, and the body is scrolled to the first hit.

URL-only filtering happens in the browser and stays instant as you type; field
queries reach into headers, cookies and bodies, so they are resolved by the API.

## Exporting what you found

- **Export chain .har** — just the numbered steps.
- **Export tree .har** — the chain plus everything it mandatorily depends on.
- **Export .har** on the Tree tab — whatever the tree currently shows, honouring
  the *mandatory only* and *include assets* toggles.

Entries are copied verbatim and kept in capture order, so an export reopens in
this tool, in the browser's network panel, or in any other HAR viewer. Re-importing
an export reproduces the same chain — there is a test for exactly that.

### Replaying the chain

**Copy as curl script** / **Download .sh** emits the chain as ordered `curl`
calls sharing a cookie jar. Values that an earlier step produces are
**re-extracted from the live response** and passed on in shell variables, so a
ticket or a CSRF token is whatever the server just issued rather than the stale
one from the capture:

```bash
TICKET="$(grab "$WORK/step01" ticket ST-414-…)"
curl … "https://idp.example/Authn/External?ticket=${TICKET}"
```

The script runs the chain **and the requests it depends on**: a step often spends
a token minted by a request that isn't itself a step, and leaving it out means
the value can't be re-extracted. Each step saves its response under `$WORK` and
checks its status against the captured one, reporting divergence at the step
where it happens.

**If the chain contains no login, the script says so at the top and refuses to
pretend.** A capture taken while already signed in has nothing in it that can
authenticate a fresh run, so every extraction will fall back to a stale value.
The fix is in the capture: clear the site's cookies and record the sign-in too.

If *Copy* is refused, the browser is blocking clipboard access because the page
isn't on `https` or `localhost`; the button falls back to a legacy copy, and
*Download .sh* always works.

## Getting around

Clicking a node in the tree selects it, which re-roots the whole view on that
request. **← Back** (or `Alt+Left`) returns to the previous selection, so you can
follow a dependency, look around, and come back.

A **Guide** button in the header explains, in the app itself: how to take a
capture that isn't missing half the flow, how to read the tree (including what
`cookie +1` means), what each export contains, and the search syntax.

## How it decides what is mandatory

Nothing in the engine knows what CAS, SAML or OAuth are. It tracks **where each
value came from**: a request carrying a value that only exists because an earlier
response emitted it depends on that response, whatever the protocol is called.

| edge | mandatory | signal |
| --- | --- | --- |
| `redirect` | yes | an earlier 3xx whose `Location` resolves to this URL |
| `token` | yes | a high-entropy value this request sends appears in an earlier response's body or headers |
| `cookie` | yes | this request sends a `name=value` an earlier response `Set-Cookie`'d |
| `initiator` | yes | Chrome's `_initiator` records what triggered the request |
| `form-post` | yes | the POST target matches a `<form action>` in an earlier page |
| `cookie-name` | yes | same cookie name, value since rotated |
| `referer` | no | the `Referer` resolves to an earlier request's URL |
| `body-link` | no | this URL appears verbatim in an earlier response body |

Values are traced from query strings, URL fragments (OAuth implicit flows), form
and JSON request bodies, and the `Authorization` / `X-CSRF-Token` / `X-Api-Key`
family of headers.

Verified against four unrelated flows: a real CAS → Shibboleth SAML2 → ASP.NET
capture, OAuth2 + PKCE with a JWT bearer and no cookies at all, a classic form
login with a CSRF token and a session cookie, and a site with no auth (which
falls back to the first document navigation).

### Labels are placed by the layout, not nudged afterwards

Where an edge label goes is decided server-side, together with the node
positions: each row gap is made exactly tall enough for the labels that belong
in it, and labels sharing a gap take separate rows when they would otherwise
touch. Positioning them in the browser cannot work, because by then the layout
is fixed — in a single-column chain there is nowhere left to move a label to,
and it ends up drawn over a node card. `backend/tests/test_layout.py` asserts no
label overlaps another label or a node, for every target and every filter
combination.

### URLs are compared normalized, not as raw strings

A trailing bare `?` means exactly what no query means, but it does not survive a
round trip through `urlsplit`/`urlunsplit` — the split records an empty query and
the `?` cannot be rebuilt from it. Whether `urljoin` preserves it has varied
between Python releases, so comparing raw URL strings made the graph depend on
the interpreter: this capture, which contains four requests whose URL ends in a
bare `?`, lost its `302 → Default.aspx?` edge under Python 3.12 and kept it
under 3.14, and with it an entire authentication flow. All URL comparison and
indexing now goes through `har.normalize_url`, and
`backend/tests/test_url_matching.py` runs the analysis under both `urljoin`
behaviours and asserts the two graphs are identical.

### The chain follows the sign-in, not just the strongest edge

Picking the strongest dependency at each fork is not enough to find the login. A
redirect outranks the token edge that carries a ticket back to the credential
POST, and the redirect's branch often dead-ends at the first page load — leaving
the login present in the graph but missing from the chain, and a replay script
that correctly but uselessly reports it cannot authenticate. When a branch still
leads to a sign-in it is preferred outright, and rank only decides between
equals. `test_a_reachable_login_is_always_on_the_chain` asserts that a login in
the capture is never left off a chain that depends on it.

### The chain is not a shortest path

A long-lived session cookie creates a single mandatory edge from an early request
straight to a late one. Shortest-path takes that shortcut and reports a two-hop
chain, hiding the entire login flow — on the real capture it collapsed 13 hops to
2. The chain is instead built by walking the strongest **proximate** cause at each
step, so cookies show up as requirements rather than as shortcuts. There is a
regression test for this.

### When a capture is missing things

Exports vary. If response bodies were stripped, values cannot be traced to their
producer and the UI says so; redirects and cookies still work. If `Referer` is
absent, navigation links disappear but token and cookie provenance is unaffected.
Analysis degrades, it never fails.

For the fullest picture, export with response content included — in Firefox,
right-click in the Network panel → *Save All As HAR*.

## Development

Two processes, with Vite proxying `/api` to the backend:

```bash
python -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
cd backend && ../.venv/bin/python -m uvicorn app.main:app --reload --port 8080
```

```bash
cd frontend && npm install && npm run dev
```

Tests:

```bash
cd backend && ../.venv/bin/python -m pytest
```

The suite runs on synthetic fixtures in `backend/tests/fixtures/`. Tests in
`test_real_capture.py` additionally run against any `.har` in the project root
and skip when there is none — captures are never committed, since they can
contain live credentials (`.gitignore` enforces this).

Analyse without the UI:

```bash
cd backend && python -m app.analyze_cli ../capture.har --target-match /api/orders
```

## Layout

```
backend/app/
  har.py          parsing and normalization (Firefox, Chrome, Charles, Fiddler…)
  provenance.py   what each request consumes and each response produces
  graph.py        edges, auth-seed detection, the chain, the required set, layout
  search.py       field-aware filtering
  store.py        persistence on the volume
  replay.py       export a chain as a curl script or a .har
  main.py         FastAPI app, serves the API and the built frontend
frontend/src/
  components/Timeline.tsx       waterfall, windowed for large captures
  components/RequestTree.tsx    the DAG, via React Flow; also places edge labels
  components/ProvenanceEdge.tsx one edge and its label chip
  components/CriticalPath.tsx   the numbered chain with reasons — the main readout
  components/Inspector.tsx      headers, cookies, params, body
  components/Highlight.tsx      marks search hits in any text
  components/Guide.tsx          the in-app explanations
  components/Logo.tsx           the mark, drawn from the same colour tokens
```
