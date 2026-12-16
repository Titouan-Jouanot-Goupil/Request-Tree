# request-tree

<img src="frontend/public/favicon.svg" width="40" align="left" hspace="12" alt="">

Upload a `.har` exported from your browser's network inspector, pick any request,
and see the chain of requests that had to happen first — from the credential
submission, through redirects, cookies and token hand-offs, to the request you
care about. The chain exports as a `.har` or as a runnable curl script.
Only admins can sign in; admins are created from the command line inside the container.

## Technologies

| Category | Technology |
|---|---|
| Backend | Python 3.12, FastAPI 0.115, uvicorn |
| Frontend | React 18, TypeScript, Vite 6, React Flow (`@xyflow/react` 12) |
| Storage | Files on a Docker volume (no database) |
| Tooling | Docker, Docker Compose (swarm-compatible), pytest |

## How to run

Every command below is also a `make` target — run `make` to list them:
`make dev`, `make prod`, `make admin NAME=alice`, `make test`, `make test-metiers` (`ONLY=notes` for one case).

### Dev

```bash
docker compose up --build
```

Create an admin (asks for the password), then open <http://localhost:8080> and sign in:

```bash
docker compose exec request-tree python -m app.admin_cli create alice
```

To run the two parts separately instead (admin: `cd backend && DATA_DIR=../tmp/data ../.venv/bin/python -m app.admin_cli create alice`, and start the backend with the same `DATA_DIR`):

```bash
python -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
cd backend && ../.venv/bin/python -m uvicorn app.main:app --reload --port 8080
```

```bash
cd frontend && npm install && npm run dev
```

### Prod

```bash
cp .env.example .env
docker compose -f compose.yml -f compose.prod.yml up -d --build
docker compose -f compose.yml -f compose.prod.yml exec request-tree python -m app.admin_cli create alice
```

### Test

```bash
.venv/bin/pip install pytest httpx
cd backend && ../.venv/bin/python -m pytest
```

End-to-end tests métiers against the captures in `captures/`:

```bash
docker compose -f compose.test.yml build
docker compose -f compose.test.yml run --rm tests
docker compose -f compose.test.yml down -v
```

Full documentation: [README-LARGE.md](README-LARGE.md)
