<!-- SPDX-License-Identifier: Apache-2.0 -->

# Building on Sane — start a new app

> **Audience.** A developer starting a **new** app on the Sane substrate.
> If you have an existing codebase to move onto Sane, read
> [`REFACTORING_ONTO_SANE.md`](./REFACTORING_ONTO_SANE.md) instead — the
> skeleton still comes from the same place, but the sequence differs.

The one rule: **new Sane apps come from `sane init`.** The CLI lays down
the canonical structure, pins `sane-core` at the current release (0.4.0 as of
sane-cli v0.1.0), and proves hello-world boots before handing the tree to
you. Hand-rolled scaffolds drift; scaffolded apps share one source of truth
for the dev-server pattern, manifest format, and pin discipline.

> **Where Sane installs from.** Sane is public. Until sane-cli and
> sane-core are on PyPI, the commands below install them from this
> repository on GitHub, with no credentials needed.

---

## 1. Prerequisites

On PATH before you start (`init` preflights these and aborts, writing
nothing, if one is missing):

| Tool | Notes |
|---|---|
| Python 3.11+ | runtime for the CLI and the scaffolded backend |
| `git` | `init` creates the repo + starter commit |
| `uv` | backend package manager (`uv sync` runs during init) |
| `node` (LTS) | frontend runtime |
| `pnpm` | frontend package manager (`pnpm install` runs during init) |
| `mkcert` *(optional)* | enables dev HTTPS at `https://<prefix>.localhost`; without it the scaffold falls back to HTTP with a notice — not a failure |

## 2. Run sane-cli (the `sane` command)

`sane init` is Sane's installer. Run it once, straight from the monorepo,
and nothing stays installed:

```bash
uvx --from "git+https://github.com/tortu-community/sane#subdirectory=cli" sane init myapp
```

The app it makes carries `bin/sane`, which runs the same sane-cli through uvx
for everything after (`bin/sane doctor`, `bin/sane upgrade`). At the end of the
run, `init` offers to install `sane` for your whole machine as well; the
default is no. To install it up front instead:

```bash
uv tool install "git+https://github.com/tortu-community/sane#subdirectory=cli"
# or, equivalently
pipx install "git+https://github.com/tortu-community/sane#subdirectory=cli"

sane --version    # expect: sane-cli 2.0.0
```

The rest of this guide writes `sane`; inside an app, `bin/sane` is the same.

## 3. `sane init <app>`

```bash
sane init myapp
```

Exactly **two prompts**:

```
App prefix (used for env vars and dev URL: <prefix>.localhost) [myapp]:
Production hostname (e.g., myapp.example.com):
```

- **Prefix** — short lowercase identifier (`^[a-z][a-z0-9]{1,19}$`), e.g.
  `demo`, `cf`. Drives the dev URL (`<prefix>.localhost`) and app-level env
  var naming. Defaults to the directory name when that validates.
- **Production hostname** — RFC-1123 hostname with at least two labels, no
  scheme/port/path, e.g. `demo.example.com`. Written into deploy config and
  the manifest.

A third prompt asks where the app's secrets live: 1Password, or a `.env`
file. It has no default. Picking `.env` shows what that means (every key in
plain text in the app folder) and asks you to confirm.

Non-interactive / CI: supply the options and no prompts appear
(`sane init myapp --prefix my --hostname my.example.com --secrets 1password
--op-vault <vault id>`). When stdin is not a TTY, `--prefix`, `--hostname` and
`--secrets` are required: a scripted run with no `--secrets` stops rather
than falling back to `.env`. `--secrets env` keeps the keys in plain text in
a git-ignored `.env` and prints the same warning.

`init` then runs seven phases (rendered as a progress checklist): validate
inputs → preflight → render project (+ `git init` and first commit) →
`uv sync` → `pnpm install` → configure the `<prefix>.localhost` dev server →
verify hello-world boot. It is **all-or-nothing**: any failure (Ctrl-C
included) leaves the target directory empty or absent — no partial scaffolds,
no staging residue. A non-empty target directory is refused before prompting.

### What you get

A booting, doctor-clean app:

- **Tree** — `backend/` (FastAPI shell bootstrapped via `create_sane_app`),
  `frontend/` (Next.js + React, landing page branded with your prefix),
  `config/`, `deploy/`, `docs/`, `scripts/`, `charter/`, plus `README.md`,
  `CHANGELOG.md`, `.gitignore`.
- **Pinned manifest** — the five-field `[tool.sane]` table in
  `backend/pyproject.toml`: `sane_core_version` (0.4.0), `app_prefix`,
  `production_hostname`, `sane_cli_version`, `scaffolded_at`. **The pin is
  yours after init** — only a human edit + commit ever changes it.
- **Constitution + charter** — `.specify/memory/constitution.md` (the
  Portfolio Constitution, the spec-kit baseline) and the `charter/` directory
  for your app's own machine-actionable definition.
- **License** — Apache-2.0 `LICENSE` + `NOTICE` by default; swap your
  product's license afterwards if you need to.
- **Foundational Alembic migration snapshot** — `backend/alembic/versions/`
  carries the substrate's baseline migrations at the pinned release.
- **`bin/sane`** — runs the sane-cli that made the app, through uvx, so the
  app never needs a machine-wide install.
- **Git repo with exactly one starter commit.**
- **Hello-world proven** — phase 7 boots the backend health endpoint and the
  frontend landing page live before declaring success.

## 4. First boot

```bash
cd myapp
./scripts/dev.sh
```

- Backend: `curl -s localhost:8000/api/v1/health` → `200 {"status": "ok", ...}`
- Frontend: open `https://<prefix>.localhost` (or `http://` if mkcert was
  absent) — the landing page acknowledges your prefix.

### Migrations

Sane's own tables (the `sane` schema) are migrated by a track that ships
inside the installed sane-core package; your app's tables have a track of
their own (`backend/alembic/`). Run both, Sane's first, wherever the app
deploys:

```bash
cd backend && python -m sane_core.cli db upgrade   # Sane's track, then the app's alembic.ini
```

From Python (a deploy hook): `sane_core.migrations.upgrade_database("alembic.ini")`.
See [DATA_MODEL.md](./DATA_MODEL.md#schemas-and-migration-tracks).

## 5. `sane doctor`

```bash
sane doctor
```

Renders a five-check health table — `manifest-present`, `manifest-schema`,
`manifest-contract`, `plugin-compat`, `dev-server` — with a "Next steps"
remedy block for every non-OK row. Exit code 0 on OK/WARN, 1 on any FAIL, so
it gates CI directly:

```yaml
- name: Sane app health gate
  run: sane doctor    # non-zero exit on any FAIL row
```

(`dev-server` may WARN "HTTP fallback" when mkcert is absent — that's fine.)

### Shared CI

sane publishes reusable workflows that an app's own workflow calls, so the
app gets the same checks sane-core runs. Pin them to a sane tag or commit,
never a branch:

```yaml
jobs:
  backend:
    uses: tortu-community/sane/.github/workflows/ci-backend.yml@<tag or sha>
    with:
      working-directory: backend
      coverage-package: app          # your package; empty skips coverage
      coverage-min: 90
      coverage-gates: |              # optional per-path floors
        app/auth/* 100
      postgres: true                 # PostgreSQL 16, TEST_DATABASE_URL set
  frontend:
    uses: tortu-community/sane/.github/workflows/ci-frontend.yml@<tag or sha>
    with:
      working-directory: frontend
  licenses:
    uses: tortu-community/sane/.github/workflows/ci-licenses.yml@<tag or sha>
    with:
      python-directory: backend
      node-directories: frontend
  security:
    uses: tortu-community/sane/.github/workflows/sec-continuous.yml@<tag or sha>
    with:
      python-directory: backend
      node-directories: frontend
```

- `ci-backend.yml`: uv sync, ruff lint and format, pytest with an overall
  coverage floor and optional per-path floors, an optional PostgreSQL server,
  and `env` lines for test settings.
- `ci-frontend.yml`: pnpm install from the lockfile, then typecheck, lint,
  unit tests and build; each command is an input (empty skips it). In a
  pnpm workspace, pass `lockfile` (the workspace root's `pnpm-lock.yaml`).
- `ci-licenses.yml`: fails on a GPL or AGPL dependency (Python through
  pip-licenses, Node through `pnpm licenses list`); LGPL is allowed and
  listed.
- `sec-continuous.yml`, for every pull request and push: gitleaks over the
  new commits (the whole history on other events; accepted findings go in
  `.gitleaksignore`, or in a `.gitleaks.toml` allowlist as Sane's own
  made-up test values do), Semgrep with the community rules at a pinned commit
  plus your repo's own rules in `.semgrep/` if it has that folder (input
  `semgrep-local-config`) (fails on ERROR-severity security rules that are
  not audit rules and on any ERROR-severity rule of your own; mark a
  reviewed false positive with `# nosemgrep` and a comment), pip-audit and
  `pnpm audit` (high or critical).
- `sec-release.yml`, before a release: all of the above plus a Trivy scan of
  each Docker image, failing on HIGH or CRITICAL vulnerabilities that have a
  fix. Pass the images as JSON:
  `images: '[{"name": "backend", "context": "backend", "file": "backend/Dockerfile"}]'`,
  and make the release job `needs:` it.

None of them needs an account, a token or a secret.

Each file's header lists every input. sane is a private repo, so another
repo can call these only once sane's Actions access setting allows repos in
the organization (Settings > Actions > General > Access).

## 6. Sane's look in your frontend: `@tortu-ai/sane-ui`

Your screens get Sane's look from the UI package in `core/ui`, the same one
the Sane console uses: the theme tokens (light and dark, WCAG 2.1 AA), the
shadcn-style primitives, `ThemeProvider` / `ThemeToggle`, the shell frame
(`ShellFrame`, `DetailDrawer`) and an opt-in PWA shell.

- **Install** it from the repository's `core/ui` folder until it is on npm
  (pin a commit; pnpm 10 also needs it in `onlyBuiltDependencies` so it can
  build itself):

  ```bash
  pnpm add "github:tortu-community/sane#<commit>&path:/core/ui"
  ```

- **Styles:** in `app/globals.css`, after Tailwind, `tw-animate-css` and
  `shadcn/tailwind.css`, add `@import "@tortu-ai/sane-ui/styles.css";`.
- **Components:** `import { Button, Card } from "@tortu-ai/sane-ui";` or one
  at a time from `@tortu-ai/sane-ui/ui/<name>`.
- **Security headers:** wrap `next.config.ts` with
  `withSaneSecurityHeaders()` and call `saneSecurity()` in `middleware.ts`
  (from `@tortu-ai/sane-ui/security`): a Content-Security-Policy with a fresh
  nonce on every page, X-Frame-Options, nosniff, Referrer-Policy,
  Permissions-Policy and the Cross-Origin-* policies, and no X-Powered-By.
  Add the hosts your screens load from (map tiles, your API if it is on
  another origin) with `csp.extend`. Give every `<form>` `method="post"`, so a
  form submitted before its script loads never puts an email or password in
  the URL.
- **PWA shell (optional):** wrap `next.config.ts` with
  `withSanePwa({ enabled: true })`, add `app/sw.ts` and `app/manifest.ts`.
  The worker caches build assets only, never an `/api` response, a page or
  anything sent with credentials.

The full guide, with every entry point and the caching table, is
[`../ui/README.md`](../ui/README.md).

## 7. Where to go next

- **Build features via the spec-kit cycle in your app.** The scaffold ships
  `.specify/` with the Portfolio Constitution as the baseline — run your
  specify → plan → tasks → implement loop inside the new repo, not in
  sane-core.
- **Your code lives app-side.** Add routers through
  `create_sane_app(title=..., description=..., extra_routers=[...])` and keep
  your domain modules in `backend/` alongside — never edit the installed
  substrate. Substrate env vars are `SANE_*`; your app's own vars use your
  prefix.
- **Wire plugins via the pin allow-list.** Installed ≠ active: a plugin loads
  only when named in `[tool.sane.plugins]` in `backend/pyproject.toml`, pinned
  to an exact version or a `git+…@ref`:

  ```toml
  [tool.sane.plugins]
  sp-example = "0.3.1"            # exact version, or a "git+…@ref" requirement string
  ```

  A pin naming an uninstalled distribution aborts startup; an
  installed-but-unpinned plugin is visibly `skipped` at
  `GET /api/v1/plugins`.

  `SANE_PLUGINS_DISABLED=<id,...>` skips a plugin without uninstalling it.
  An admin can also switch a pinned plugin on and off at `/admin/plugins`,
  without a redeploy (see "Switching plugins on and off" in
  [`PLUGIN_DEV.md`](./PLUGIN_DEV.md)).
  See [`PLUGIN_DEV.md`](./PLUGIN_DEV.md) for authoring.
- **Absorb new sane-core releases deliberately.** `sane upgrade --check`
  (flag: changelog delta, mutates nothing) → `sane upgrade` (verify:
  scratch-venv suite run + report under `.sane/verify-reports/`) → fix
  anything the report names → adopt by hand-editing
  `[tool.sane].sane_core_version` and committing. That key is also checked
  at startup: `create_sane_app` refuses to run (`SaneVersionError`) when the
  installed sane-core doesn't match it. Per-release adoption notes
  are the upgrade notes in [`CHANGELOG.md`](../CHANGELOG.md).
- **Deploying?** The substrate's droplet runbook is
  [`../DEPLOY.md`](../DEPLOY.md).

---

*Created 2026-07-04 against sane-cli v0.1.0 (scaffolds pinned to sane-core
0.4.0). Command surface per `sane-cli/specs/001-sane-base-cli/contracts/cli-surface.md`;
CLI decisions per ADR_S0002, upgrade discipline per ADR_S0001.*
