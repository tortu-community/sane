# Setup — Local Development

> Local dev setup for working on **sane-core itself**. To build an app *on*
> the substrate, start from [`BUILDING_ON_SANE.md`](./BUILDING_ON_SANE.md)
> instead — `sane init` handles all of this for a scaffolded app.

---

## Prerequisites

| Tool | Version | Purpose |
|---|---|---|
| Git | 2.40+ | Version control |
| Docker | 25+ | Container runtime |
| Docker Compose | v2 (built-in) | Multi-container orchestration |
| Python | 3.11 | Backend runtime |
| uv | latest | Python package/venv manager (Astral) |
| Node | 20 LTS | Frontend runtime |
| pnpm | 9+ | Node package manager |

### Install uv

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# verify
uv --version
```

### Install pnpm

```bash
# corepack is the official way
corepack enable
corepack prepare pnpm@latest --activate

# verify
pnpm --version
```

---

## Initial Setup

```bash
# Clone
git clone https://github.com/Tortu-Sane/sane-core.git
cd sane-core

# Environment
cp .env.example .env

# Generate secrets (one per line; paste into .env)
python3 -c "import secrets; print('SECRET_KEY=' + secrets.token_hex(32))"
python3 -c "from cryptography.fernet import Fernet; print('CONNECTIONS_MASTER_KEY=' + Fernet.generate_key().decode())"
```

Choose where secrets live with `SECRETS_PROVIDER` in `.env`: `env` keeps the
values in `.env` itself; `1password` leaves them empty and fetches them through
the `op` CLI when a command starts (set `OP_VAULT` to the vault's ID). Commands
that need secrets run through `scripts/with-secrets.sh`; `scripts/dev.sh` does
this for you. Then edit `.env`:
- Paste the generated values into `SECRET_KEY` and `CONNECTIONS_MASTER_KEY`
- Set `POSTGRES_PASSWORD` (any value; it is the dev database's password)
- (Optional) AI is off by default. To turn on the Design Agent, install the `ai` extra (`uv sync --extra ai`) and set `SANE_MODEL_PROVIDER` to `anthropic` (with `ANTHROPIC_API_KEY`), `openai` (with `OPENAI_API_KEY`), or `local` for a model server you run yourself, with `SANE_LOCAL_MODEL_URL` (see `.env.example`; new to local AI: https://sane.build/local-ai)
- (Optional) Plugin-host controls: `SANE_PLUGINS_DISABLED`, `SANE_PYPROJECT_PATH` — see `.env.example`

---

## Start Dev Environment

```bash
./scripts/dev.sh
```

This starts:
- Backend (uvicorn with `--reload`) on port 8000
- Frontend (Next.js dev server) on port 3000
- Postgres 16 (`postgres` service, data in the `sane_dev_postgres` volume),
  published on `127.0.0.1:5432`

Sane runs only on Postgres, in dev and tests too: a SQLite `DATABASE_URL` is
refused at startup. The backend container gets its URL from the `POSTGRES_*`
values in `.env`.

Open `http://localhost:3000`. Register → log in → dashboard.

---

## Manual Start (without Docker)

### Backend

The backend still needs Postgres. Start just the database container, and point
`DATABASE_URL` at it:

```bash
scripts/with-secrets.sh docker compose up -d postgres
export DATABASE_URL=postgresql+asyncpg://sane:<POSTGRES_PASSWORD>@localhost:5432/sane
```

```bash
cd backend
uv sync                     # create .venv, install deps
uv run alembic upgrade head # apply migrations
uv run uvicorn sane_core.main:app --reload --host 0.0.0.0 --port 8000
```

### Frontend

```bash
cd frontend
pnpm install   # installs the whole pnpm workspace (core/) and builds ui/
pnpm dev
```

The JavaScript side of `core/` is one pnpm workspace: the console in
`frontend/` and the shared UI package `@tortu-ai/sane-ui` in `ui/` (tokens,
primitives, shell frame, opt-in PWA shell; see `ui/README.md`). The lockfile
is `core/pnpm-lock.yaml`. `pnpm install` builds `ui/` to `ui/dist/`; while you
edit the package, keep `pnpm --filter @tortu-ai/sane-ui dev` running so the
console picks up the changes.

Open `http://localhost:3000`.

---

## Running Tests

The backend tests run on Postgres. They read the server from
`TEST_DATABASE_URL` (default
`postgresql+asyncpg://postgres:postgres@localhost:5432/sane_test`). The suite
builds the schema once into a template database and gives every test a fresh
database cloned from it, so no state is shared between tests; every database it
makes is named after the `TEST_DATABASE_URL` database (`sane_test_...`) and
dropped afterwards. The user needs permission to create databases. Against the
dev container:

```bash
scripts/with-secrets.sh docker compose up -d postgres
export TEST_DATABASE_URL=postgresql+asyncpg://sane:<POSTGRES_PASSWORD>@localhost:5432/sane_test
```

CI runs the same suite against a `postgres:16` service container.

```bash
# Full suite
./scripts/test.sh

# Backend only (with coverage)
cd backend
uv run pytest --cov=sane_core --cov-report=term-missing

# Auth coverage must be 100% (enforced in CI)
uv run pytest --cov=sane_core/auth --cov-fail-under=100

# UI package (typecheck, lint, unit tests, build)
cd ui
pnpm typecheck && pnpm lint && pnpm test:unit && pnpm build

# Frontend type check
cd frontend
pnpm tsc --noEmit

# Frontend build
cd frontend
pnpm build
```

---

## Running Security Audits

```bash
./scripts/security.sh
```

Runs:
- `pip-audit` against `backend/uv.lock`
- `pnpm audit` against `pnpm-lock.yaml` (the whole pnpm workspace)

Fails on HIGH or CRITICAL findings.

---

## Creating a Database Migration

When backend models change:

```bash
cd backend
uv run alembic revision --autogenerate -m "describe the change"
# review the generated file in sane_core/alembic/versions/
uv run alembic upgrade head
```

Never edit a migration after it's been applied to any database other than your own. Write a new migration to correct.

---

## Adding a shadcn Component

```bash
cd frontend
pnpm dlx shadcn@latest add <component-name>
# e.g.
pnpm dlx shadcn@latest add button
pnpm dlx shadcn@latest add form
```

The CLI writes the source to `frontend/components/ui/<component-name>.tsx`.
Sane's primitives live in the UI package, so move the file to
`ui/src/components/ui/`, change its imports to relative ones with a `.js`
extension (`import { cn } from "../../lib/utils.js"`), and import it in the
console as `@tortu-ai/sane-ui/ui/<component-name>`. Any new npm dependency it
needs goes in `ui/package.json`.

From extended registries:

```bash
# originui (batteries-included shadcn-style components)
pnpm dlx shadcn@latest add https://originui.com/r/<component-name>.json

# tremor (dashboards/charts)
# see tremor.so for specific component URLs
```

---

## Stopping the Dev Environment

```bash
# Docker
docker compose down

# Manual
# Ctrl+C the uvicorn and pnpm dev processes
```

---

## Troubleshooting

### "Address already in use" on port 8000 or 3000

Another process is holding the port. Find and kill:
```bash
lsof -ti:8000 | xargs kill -9   # backend
lsof -ti:3000 | xargs kill -9   # frontend
```

### Migrations won't apply

Check `DATABASE_URL`. It must be a Postgres URL, `postgresql+asyncpg://user:password@host:5432/name` (the `+asyncpg` is the async driver); Sane refuses a SQLite URL. Check the database is up: `docker compose ps postgres`.

### "CONNECTIONS_MASTER_KEY must be a 32-byte urlsafe-base64 encoded value"

The value from `Fernet.generate_key()` is already correctly formatted — paste it verbatim including the trailing `=`. Do not wrap in quotes.

### pnpm install fails with a lockfile mismatch

```bash
cd frontend
pnpm install --frozen-lockfile=false
```

Then commit the updated `core/pnpm-lock.yaml` in a follow-up.

---

*Last updated: 2026-07-04 — verified against v0.4.0 (org URL corrected, phase-scaffold framing removed, plugin-host env vars noted).*
