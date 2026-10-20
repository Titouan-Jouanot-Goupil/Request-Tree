# request-tree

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

There is also **Copy as curl script** / **Download .sh**, which emits the chain as
ordered curl calls sharing a cookie jar.

## Getting around

Clicking a node in the tree selects it, which re-roots the whole view on that
request. **← Back** (or `Alt+Left`) returns to the previous selection, so you can
follow a dependency, look around, and come back.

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
```
