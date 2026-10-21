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
docker compose up -f compose.yml -f compose.prod.yml -d --build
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
