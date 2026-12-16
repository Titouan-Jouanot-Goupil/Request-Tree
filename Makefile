# request-tree -- the commands from README-LARGE.md, one word each.
# `make` alone lists them.

VENV    := .venv
PY      := $(CURDIR)/$(VENV)/bin/python
PROD    := docker compose -f compose.yml -f compose.prod.yml
TESTS   := docker compose -f compose.test.yml
# One tests-metiers case: make test-metiers ONLY=notes
ONLY    ?=

.DEFAULT_GOAL := help
.PHONY: help install dev dev-backend dev-frontend prod prod-down prod-logs \
        admin admin-list test test-backend test-frontend test-metiers test-metiers-offline

help: ## list the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-22s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- dev

install: ## local venv (backend + test deps) and frontend packages
	test -d $(VENV) || python3 -m venv $(VENV)
	$(VENV)/bin/pip install -q -r backend/requirements.txt pytest httpx
	cd frontend && npm install

dev: ## the whole app in docker, rebuilt, on http://localhost:8080
	docker compose up --build

dev-backend: ## the API with auto-reload on :8080 (needs make install)
	cd backend && $(PY) -m uvicorn app.main:app --reload --port 8080

dev-frontend: ## Vite with hot reload, proxying /api to dev-backend
	cd frontend && npm run dev

# ---------------------------------------------------------------- prod

prod: ## build and start in the background (creates .env from the example once)
	test -f .env || cp .env.example .env
	$(PROD) up -d --build

prod-down: ## stop prod; captures stay on the sessions volume
	$(PROD) down

prod-logs: ## follow the prod logs
	$(PROD) logs -f

# Only admins can sign in, and this is the only way to make one. The password is
# asked at the terminal. Other actions: passwd <name>, delete <name>.
admin: ## create an admin in the running prod container: make admin NAME=alice
	@test -n "$(NAME)" || { echo "usage: make admin NAME=<username>"; exit 2; }
	$(PROD) exec request-tree python -m app.admin_cli create $(NAME)

admin-list: ## list the admins
	$(PROD) exec request-tree python -m app.admin_cli list

# ---------------------------------------------------------------- tests

test: test-backend test-frontend ## unit tests and typecheck

test-backend: ## pytest
	cd backend && $(PY) -m pytest -q

test-frontend: ## TypeScript typecheck
	cd frontend && npm run typecheck

# Live: signs in to the real sites with the credentials it asks for. Always
# takes the stack down afterwards, pass or fail, so nothing is left running.
test-metiers: ## tests metiers against the production image (asks for credentials)
	$(TESTS) build
	$(TESTS) run --rm tests $(if $(ONLY),--only $(ONLY)) ; status=$$? ; \
	  $(TESTS) down -v ; exit $$status

test-metiers-offline: ## tests metiers without the live replay: analysis and scripts only
	$(TESTS) build
	$(TESTS) run --rm tests --no-credentials $(if $(ONLY),--only $(ONLY)) ; status=$$? ; \
	  $(TESTS) down -v ; exit $$status
