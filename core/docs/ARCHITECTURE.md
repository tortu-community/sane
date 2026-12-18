# Architecture — Overview

> This is a condensed, human-readable overview. Decision records published with the code are in [`adr/`](./adr); the earlier design history is kept privately.

---

## What Sane Is

A unified operations workspace — a personal app OS. One login, everything in reach. Manages websites, apps, content, credentials, analytics, and AI agents from a single operator console.

---

## The Four Tiers

| Tier | Category | Examples | Relationship |
|---|---|---|---|
| 1 | Sane Apps | Open Parcels, Genbu | Standalone Sane instances via manifest + SSO |
| 2 | WordPress | verdad.pro, client sites | Bridged by `tortu-sane-connect` plugin |
| 3 | Platform adapters | Substack, Medium, Ghost | Publishing destinations + stat sources |
| 4 | Internal plugins | GA, Jira, Asana | Live inside Sane's UI |

---

## Core Modules

| Module | Responsibility |
|---|---|
| Auth | Session-based login (Google OAuth, Microsoft personal OAuth, magic link via Resend, email+password), two-step sign-in with an authenticator app (required for admins), SSO issuance for Tier 1 |
| Registry | Tier 1-3 connection tracking, manifest fetch, health polling |
| Workspace | Content editor, multi-destination publisher, analytics aggregator |
| Connections Hub | Fernet-encrypted credential storage, delegated tokens |
| Plugin System | Tier 4 extension architecture — plugin host: entry-point discovery, pin gate, sockets, crash isolation (see below) |
| Theme Engine | DB-backed themes, LCH tokens, live switching |
| Design Agent | PydanticAI-backed theme + component generator; opt-in (the `ai` extra and `SANE_MODEL_PROVIDER`) |

---

## Plugin Host (ADR_S0013 / ADR_S0003 / ADR_S0004)

Plugins are discovered, gated, loaded, and isolated by the host in `backend/sane_core/plugins/`:

- **Discovery** — the `sane.plugins` entry-point group (`importlib.metadata`). The single remaining built-in (Design Agent) rides the identical path via `backend/pyproject.toml`; since 0.5.0 the blog target fulfillers are **external distributions** consumed from the [sane-plugins](https://github.com/Tortu-Sane/sane-plugins) monorepo (`sane-plugin-publish`, `sane-plugin-aggregate` — Extraction Wave 1, spec 003).
- **Pin gate** — *installed ≠ active*. External plugins load only when named in the consuming app's `[tool.sane.plugins]` table (exact version or `git+…@ref`), read via `tomllib` (walk-up search from CWD; `SANE_PYPROJECT_PATH` overrides). A pin naming an uninstalled distribution aborts startup; an installed-but-unpinned plugin is visibly `skipped`. Install = pin + redeploy; uninstall = unpin + redeploy.
- **External-dist consumption (dev)** — sane-core's own dev environment eats this contract: `backend/pyproject.toml` carries a `plugins` dependency-group (`sane-plugin-publish==0.1.0`, `sane-plugin-aggregate==0.1.0`), `[tool.uv.sources]` path-editable entries pointing at the sibling `sane-plugins` checkout, and real `[tool.sane.plugins]` pins, with `[tool.uv] default-groups = ["dev", "plugins"]` so `uv sync`/`uv run` install them. **Consequence (research R6):** installing without the `plugins` group (`uv sync --no-default-groups`) while the pin table names them is a hard `plugin.missing` boot failure — always sync with default groups.
- **Bare substrate after 0.5.0** — with no blog plugins pinned/installed, the substrate boots clean and degrades visibly, not silently: the plugin listing shows `design-agent` only; no `core/publish`/`core/aggregate` bindings resolve; a publish to a platform connection records a SKIPPED attempt ("Connection type '…' is not a publishing platform."); stats roll-up rows carry "Not a publishing platform." while other sources still report. What a bare substrate *cannot* do anymore: reach any Tier 3 blog platform. A pin naming an uninstalled plugin distribution is the one hard failure (`plugin.missing` at startup, by design).
- **Sockets** — named/typed/versioned extension points (`sane_core/plugins/sockets/`). v1 catalog: `core/publish` + `core/aggregate`, both FANOUT; the workspace publisher/aggregator are the consumers and the `publish`/`aggregate` plugins bind the Ghost/Substack/Medium adapters as fulfillers (adapter classes live once, in `sane_plugin_publish.adapters`). Version skew degrades visibly (`incompatible` bindings are excluded from resolution, never fatal). Authors prove conformance with `sane_core.plugins.sockets.testing.assert_fulfills`.
- **Crash isolation** — in-process boundaries at load, dispatch, route, and shutdown seams; error summaries are secret-free (see `docs/SECURITY.md` → Deploy-Time Decisions for the limits).
- **Opt-out flags** — `SANE_PLUGINS_DISABLED=<id,…>` skips any plugin (built-ins included) without uninstalling; it stays visible as `skipped`/`disabled`. Works against the post-0.5.0 ids (`publish`, `aggregate` — `blog-targets` retired).
- **Switches** — a super admin switches a pinned plugin off and on at `/admin/plugins` (`sane.plugin_switches`). Off stops its routes (404 `plugin_off`), tasks and nav at once and keeps its data; its code stays loaded until a restart, after which it isn't imported (`skipped`/`switched_off`). Built-ins can't be switched. See PLUGIN_DEV.md.
- **Status surface** — `GET /api/v1/plugins` lists every discovered plugin (`loaded | failed | skipped | incompatible`) with `fulfills`/`targets`; UIs filter nav rendering to `status.state == "loaded"`. Load order is deterministic (sorted by plugin id) — never operator-configurable.

---

## Stack Summary

- **Backend:** Python 3.11, FastAPI, Pydantic v2, SQLAlchemy 2.0 async, Alembic, uv, ruff
- **Frontend:** Next.js 16 (App Router), React 19, TypeScript strict, Tailwind 4, shadcn/ui, pnpm
- **Storage:** PostgreSQL (dev, tests and prod), Fernet-encrypted secrets
- **Deploy:** Docker + docker-compose, nginx, self-hosted
- **AI (opt-in, model-agnostic):** none in a default install. With the `ai` extra, PydanticAI on Anthropic, OpenAI or a local OpenAI-compatible server (`SANE_MODEL_PROVIDER` = `anthropic` / `openai` / `local`)

---

## The Sane App Contract

Every Tier 1 and Tier 2 connection must serve:

```
GET  /.well-known/sane-manifest.json     # Discovery
GET  /api/v1/health                      # Health check
GET  /api/v1/sane/content                # List content items
POST /api/v1/sane/content                # Create/publish content
GET  /api/v1/sane/analytics              # Stats summary
```

Manifest, health, and auth are required. Content and analytics endpoints are capability-gated (declared in the manifest's `capabilities` array).

Full contract spec: `docs/APP_CONTRACT.md`.

---

## Security Baseline

See `docs/SECURITY.md` for the full table. Highlights:

- Passwords: Argon2id via pwdlib (old bcrypt hashes rehashed at the next sign-in)
- Sessions: `secrets.token_hex(32)` in httpOnly cookies
- OAuth (Google, Microsoft personal/consumers): authorization-code + PKCE + state, verified emails only
- Magic links: single-use `secrets.token_hex(32)`, 15-min expiry, SHA-256 hash at rest; sent via pluggable provider (default: Resend)
- Credentials: Fernet-encrypted at rest, master key from env
- SSO: RS256 JWTs, 15-min expiry
- CORS: allowlist only, no wildcards in prod

---

## ADRs (Architecture Decision Records)

The first decisions were recorded before the code was published and are kept privately. They were:

| # | Title | Status |
|---|---|---|
| 0001 | Frontend Stack (Next.js 15 + shadcn/ui) | Accepted |
| 0002 | Inference Provider | Accepted |
| 0003 | Module Architecture & Shell Contract | Accepted |
| 0004 | Genbu Extraction Strategy | Accepted |
| 0005 | Quarry Module | Accepted |
| 0006 | Settings Architecture | Accepted |
| 0007 | Shell Implementation Plan | Accepted |
| 0008 | Project Taxonomy Alignment | Proposed |

---

Later decision records, numbered S0017 and up, are in [`adr/`](./adr).
