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

### Prod

```bash
docker compose -f compose.yml -f compose.prod.yml up -d --build
```

Then open <http://localhost:8080> and drop in a `.har`.

Copy `.env.example` to `.env` first if you want to change the port, the upload
limit, or the sub-path. There is no nginx in this project by design — put your
own reverse proxy in front of it.

### Docker Swarm

The compose file is swarm-safe: no `container_name`, no `depends_on`, no bind
mounts, no top-level `restart:`. Build first — `docker stack deploy` ignores
`build:` and uses `image:`.

```bash
docker compose build
docker stack deploy -c compose.yml request-tree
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
| `MAX_POST_TEXT` | `262144` | largest request body kept verbatim for replay |
| `DATA_DIR` | `/data` | where captures are stored |

### Development

>Use docker compose :
```bash
docker compose up --build
```

>Or launch parts of the project :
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
`test_real_capture.py` additionally run against any `.har` in `captures/` and
skip when there is none — captures are never committed, since they can contain
live credentials (`.gitignore` enforces this).

## Tests métiers

Unit tests prove the pieces work. These prove the **product** works: they drive
the image that is about to ship, end to end, against a real capture — upload it,
build the tree for the request that matters, generate the replay script, ask for
credentials at the terminal, run it against the live site, and check that what
comes back is the page you actually wanted rather than a login form answering
200.

```bash
docker compose -f compose.test.yml build
docker compose -f compose.test.yml run --rm tests
docker compose -f compose.test.yml down -v
```

The server is `request-tree:latest` unmodified; the runner is a third Dockerfile
stage built `FROM` it, adding only curl and the harness. Production never runs
these — `compose.yml` pins `target: runtime`.

Put your capture in `captures/` (see the README there). A case whose capture is
absent skips, so this works on a clean clone and the suite does not depend on
any one site staying up.

The output is one redacted transcript, written to be read and pasted: every call
with its status and timing, every check with the value found beside the value
expected, the whole chain, and the full replay log. Secrets become
`<kind:length:hash>`, salted per run, so you can still tell that the ticket
extracted at step 14 is the one sent at step 15 without the value appearing
anywhere. Credentials are prompted for, held in memory, passed to the script's
environment, and gone when the container exits; `/tmp` in both containers is a
tmpfs, so the cookie jar and the saved responses never touch a disk.

The exit code says who to look at:

| code | meaning |
| --- | --- |
| 0 | everything passed |
| 1 | a regression **in this project** — the offline stages analyse a stored capture, so these are deterministic |
| 2 | the live site no longer matches the capture, or this machine has no network, credentials or capture |
| 3 | the harness itself, including a redaction leak |

```bash
cd backend && python -m btests --list              # what cases exist
python -m btests --only agenda --no-credentials     # offline stages only
```

Adding a case means dropping a `.har` into `captures/` and copying the nearest
existing one — the capture, the target, the expected tree shape and the page
markers are all declarations in that one file, and the harness never changes.
Three shipped cases cover deliberately different shapes:

| case | shape |
| --- | --- |
| `agenda` | CAS → Shibboleth SAML2 → ASP.NET, 13 hops, an HTML page at the end |
| `river-login` | a single-page app whose login is a JSON POST and whose answer is JSON |
| `river-session` | two requests linked only by an identifier the browser generated |

An exported script never carries a value it should be given. Credentials and
client-minted identifiers alike are read from the environment with no default,
so a script that is shared is not a credential — and the suite asserts that,
rather than assuming it.

Run a script with nothing set and it lists every value it needs, explains each
one, and stops without sending anything. `RT_PASSWORD` explains itself;
`RT_SESSION_ID` does not, so the script says where the value comes from, which
step establishes it, and how to generate one. The same ground is covered in the
app under **Guide → Values the script asks for**.

The counts a case asserts are floors, not fingerprints. A re-capture of the same
workflow took the agenda case from 356 to 482 requests and 28 to 34 ancestors
purely because the operator clicked around more; every structural fact held.
Exact counts would have reported four failures and no information.

Analyse without the UI:

```bash
cd backend && python -m app.analyze_cli ../capture.har --target-match /api/orders
```

## On a phone

Below 760px the two-pane layout cannot work — the left pane alone has a 380px
floor — so the app shows one pane at a time with a switcher, and picking a
request moves to the detail side. Rows get taller for touch, the waterfall bar
and size column give way to the URL, the minimap goes, and the guide opens
full-screen. The breakpoint lives in `frontend/src/useMedia.ts` and
`styles.css`; the two behavioural parts (the switcher and the row height) read
it from the hook, because the timeline positions every row itself and the
windowing maths has to agree with the CSS.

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
backend/btests/       tests metiers: the acceptance suite (see "Tests metiers")
  case.py             what a case declares; stages.py expands it
  redact.py           obfuscation, and the audit that proves it worked
  cases/              one file per capture -- the only site-specific code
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
