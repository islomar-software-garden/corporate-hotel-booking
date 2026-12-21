.DEFAULT_GOAL := help
SHELL := /bin/bash

.PHONY: help setup check-npm dev down clean-dev clean-worktrees up check check-backend check-backend-typescript check-frontend check-deps check-workflows lint-backend lint-backend-typescript lint-frontend test-backend test-backend-typescript test-frontend test-scripts test e2e format mutate review-agreement infra-plan infra-apply

help: ## List targets
	@grep -E '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

setup: check-npm ## Install local dependencies and the repo git hooks
	cd backend && uv sync --locked
	cd backend-typescript && npm ci
	cd frontend && npm ci
	cd e2e && npm ci && npx playwright install chromium
	ln -sf ../../scripts/git-hooks/pre-commit .git/hooks/pre-commit

# Keep 11.10.0 equal to MIN_NPM in scripts/run_e2e.py.
check-npm: ## Fail if npm is too old to honour min-release-age in .npmrc
	@v=$$(npm --version); printf '%s\n' 11.10.0 "$$v" | sort -V -C || \
		{ echo "npm $$v ignores min-release-age in .npmrc. Use Node 24 from .nvmrc (npm >= 11.10)."; exit 1; }

# The mkdir runs first: a missing frontend/node_modules would be created by Docker as root,
# and `npm ci` on the host then fails (CHB-138).
dev: ## Run backend and frontend with hot reload (http://localhost:5173), Grafana (http://localhost:3000)
	mkdir -p frontend/node_modules
	docker compose up --build backend frontend lgtm

up: ## Run the production image locally (http://localhost:8080)
	docker compose --profile prod up --build app

down: ## Stop all containers
	docker compose --profile prod down

# The volumes are this checkout's compose project only (named after its folder). See CHB-138.
clean-dev: ## Remove this checkout's containers and volumes, and loop-detector state older than 7 days
	docker compose --profile prod down --volumes --remove-orphans
	python3 -I factory/hooks/warn_edit_loops.py --prune

# CHB-215: runs on the host (git, gh and docker). See factory/clean_worktrees.py for what it keeps.
clean-worktrees: ## Remove worktrees, local branches and sandbox volumes of merged or closed PRs (DRY_RUN=1: list only)
	DRY_RUN=$(DRY_RUN) python3 -I factory/clean_worktrees.py

check: check-backend check-backend-typescript check-frontend check-deps check-workflows ## Lint, typecheck and test everything (the pre-commit gate)

check-backend: lint-backend test-backend

check-backend-typescript: lint-backend-typescript test-backend-typescript

check-frontend: lint-frontend test-frontend

check-deps: test-scripts
	python3 -I scripts/check_playwright_image.py
	python3 -I scripts/check_sessions_redacted.py
	python3 -I scripts/check_doctoc_title.py
	python3 -I scripts/check_release_age.py backend/uv.lock
	python3 -I scripts/check_guard_tests.py

# CHB-189: zizmor, pinned in backend/uv.lock, scans the workflows. Findings of medium severity
# or above fail. --offline: no token in the sandbox or this CI step, so the online audits
# (known-vulnerable-actions, impostor-commit, ref-confusion) do not run. --color never: GitHub
# Actions makes zizmor color its output, which tests and log readers then have to strip.
# Ignore one finding: `# zizmor: ignore[<audit>]` on the flagged line, with a one-line reason above it.
# `=`, not `?=`: only the command line (`make check-workflows WORKFLOWS=<path>`) overrides it.
WORKFLOWS = $(CURDIR)/.github/workflows
# CHB-265: actionlint checks syntax, expressions and `run:` scripts. It comes from
# .devcontainer/install-actionlint.sh, in the sandbox image and in CI.
# actionlint 1.7.12 does not know the `vulnerability-alerts` token scope yet. GitHub documents it
# (docs: github-token-available-permissions), and ci.yml needs it (CHB-145). Only that message is ignored.
# `-shellcheck= -pyflakes=`: actionlint runs them when they are on PATH. The CI runner has shellcheck,
# the sandbox has neither, so without the flags the same commit could pass here and fail in CI.
check-workflows: ## Scan .github/workflows with zizmor (medium severity or above fails) and actionlint
	cd backend && uv run --locked zizmor --offline --color never --min-severity medium "$(WORKFLOWS)"
	actionlint -no-color -shellcheck= -pyflakes= -ignore 'unknown permission scope "vulnerability-alerts"\.' \
		$$(find "$(WORKFLOWS)" -maxdepth 1 -name '*.y*ml' | sort)

lint-backend: ## Lint and typecheck the backend (ruff and pyright)
	cd backend && uv run --locked ruff format --check . && uv run --locked ruff check . && uv run --locked pyright

lint-backend-typescript: ## Lint, typecheck and build the TypeScript backend (oxfmt, oxlint, tsc and rolldown)
	cd backend-typescript && npm run -s format:check && npm run -s lint && npm run -s typecheck && npm run -s build

lint-frontend: ## Lint and typecheck the frontend (prettier, oxlint and tsc)
	cd frontend && npm run -s format:check && npm run -s lint && npm run -s typecheck

format: ## Format all code
	cd backend && uv run --locked ruff format . && uv run --locked ruff check --fix .
	cd backend-typescript && npm run -s format
	cd frontend && npm run -s format

test: test-backend test-backend-typescript test-frontend test-scripts ## Run all the tests: both backends, frontend, scripts and factory (no lint, types or repository checks)

# FILE=<path> runs one test file, relative to the package folder (backend/, backend-typescript/, frontend/).
# Only a FILE given on the command line counts: a FILE exported in the shell is ignored.
TEST_FILE := $(if $(filter command line,$(origin FILE)),$(FILE))
test-backend: ## Run backend tests (no lint or types; FILE=tests/test_health.py runs one file)
	cd backend && uv run --locked pytest $(TEST_FILE)

test-backend-typescript: ## Run the TypeScript backend's tests (no lint or types; FILE=tests/health.test.ts runs one file)
	cd backend-typescript && npm test$(if $(TEST_FILE), -- $(TEST_FILE))

test-frontend: ## Run frontend tests (no lint or types; FILE=src/App.test.tsx runs one file)
	cd frontend && npm test$(if $(TEST_FILE), -- $(TEST_FILE))

test-scripts: ## Run the scripts and factory tests (no lint or types)
	python3 -I -m unittest discover -s scripts/tests
	python3 -I -m unittest discover -s factory/tests

# Installs what is missing and starts the production container when nothing answers on
# :8080. With APP_URL set it tests that URL and starts nothing. See scripts/run_e2e.py.
e2e: ## Run Playwright (starts the production container if needed; APP_URL=<url> tests a running app)
	@python3 -I scripts/run_e2e.py

mutate: ## Mutation testing for the backend
	cd backend && uv run --locked mutmut run

# SINCE=YYYY-MM-DD changes the first merge date. See factory/review/agreement.py and ADR-ea8c, stage 1.
review-agreement: ## Human agreement with the review verdict on merged PRs (ADR-ea8c stage 1)
	python3 -I factory/review/agreement.py $(if $(SINCE),--since $(SINCE))

TF_ENV = GOOGLE_OAUTH_ACCESS_TOKEN=$$(CLOUDSDK_ACTIVE_CONFIG_NAME=chb gcloud auth print-access-token) \
	TF_VAR_billing_account=$$(CLOUDSDK_ACTIVE_CONFIG_NAME=chb gcloud billing projects describe chb-factory-a92932 --format='value(billingAccountName)' | sed 's\#billingAccounts/\#\#')

# scripts/infra_guard.py refuses unless the checkout is main, equal to origin/main, with no local
# changes in infra/, Makefile or scripts/. The first line checks that before gcloud is asked for a token.
# A destroy or replace fails both targets unless ALLOW_DESTROY lists exactly those addresses.
infra-plan: ## Terraform plans for GCP and GitHub, saved in infra/.plans/ (from main only)
	@python3 -I scripts/infra_guard.py git
	@test -n "$$TF_VAR_alert_email" || { echo "Set the alert address first: export TF_VAR_alert_email=<address> (see infra/README.md)"; exit 1; }
	export $(TF_ENV) GITHUB_TOKEN=$$(gh auth token) && test -n "$$TF_VAR_billing_account" && \
	python3 -I scripts/infra_guard.py plan

infra-apply: ## Apply the plans saved by infra-plan, only if made from the current main
	@python3 -I scripts/infra_guard.py git
	export $(TF_ENV) GITHUB_TOKEN=$$(gh auth token) && \
	python3 -I scripts/infra_guard.py apply
