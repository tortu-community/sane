<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/sane-avatar-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="brand/sane-avatar-light.svg">
    <img alt="The Sane logo: a seed with a sprouting leaf" src="brand/sane-avatar-light.svg" width="160">
  </picture>
</p>

# sane-core

The runtime every Sane app installs. It gives an app sign-in, groups and
roles, plugins, demo mode, encrypted connections, background jobs,
translations and an audit log, so the app only writes what makes it
different.

**Website:** [sane.build](https://sane.build) · **Live demo:** [demo.sane.build](https://demo.sane.build) · **Repo overview:** [../README.md](../README.md)

sane-core 1.1 is in alpha (`1.1.0a3`). Releases are tagged `core/v*` and
attach a wheel and an sdist; see
[Releases](https://github.com/tortu-community/sane/releases) and
[`CHANGELOG.md`](./CHANGELOG.md).

## The name

*Sane* (核) is Japanese for the pit or kernel of a fruit, the seed that new
growth comes from. Read it as the English word, sound and considered, and
that works too. Both are the promise: a steady base, not a framework of the
month.

## Using it in an app

An app lists sane-core as a pinned dependency and never copies its code.
The easiest start is the `sane` command, which writes a new app already
pinned and wired up:

```bash
uv tool install "git+https://github.com/tortu-community/sane#subdirectory=cli"
sane init my-app
```

Inside, the app boots through one factory:

```python
from sane_core.main import create_sane_app

app = create_sane_app(title="My App", description="...", extra_routers=[my_router])
```

New versions are adopted on purpose: flag, verify, fix, adopt.
`sane upgrade --check` reports what a new version changes and `sane upgrade`
tries it; the pin change itself is a human edit and commit.

## What it provides

| Area | What you get |
|---|---|
| **Sign-in** | Email and password, Google, Microsoft, Authentik and magic links; account linking; hashed server-side sessions; two-step sign-in required for admins |
| **Groups and roles** | Every app row belongs to a group and every read goes through one scoped query; admin, member and viewer roles plus the app's own |
| **Plugins** | Entry-point discovery gated by the app's own allow-list (installed is not active); switched on per app; crash isolation; status at `GET /api/v1/plugins` |
| **Demo mode** | `DEMO=true` turns a copy of the app into a public demo with a banner, a "Try the demo" button and fake data that resets every six hours |
| **Connections** | Keys and tokens for outside services, Fernet-encrypted |
| **Jobs** | Background jobs and periodic tasks with a worker ([`docs/JOBS.md`](./docs/JOBS.md)) |
| **Translations** | English, Spanish and French; admins can reword any string without a release |
| **Screens** | A Next.js frontend and shared design tokens in [`ui/`](./ui) (`@tortu-ai/sane-ui`), with light and dark themes |
| **Deploy** | Docker images, a compose stack and a single-server runbook ([`DEPLOY.md`](./DEPLOY.md)) |

## Security and accessibility

CI runs gitleaks, Semgrep, pip-audit, pnpm audit, Trivy image scans, a ZAP
baseline scan, tenant-isolation tests and axe at WCAG 2.1 AA. High or
critical findings block a release.

- [`docs/SECURITY.md`](./docs/SECURITY.md): the security baseline and threat model.
- [`docs/ASVS_L1.md`](./docs/ASVS_L1.md): where sane-core stands against OWASP ASVS Level 1.
- [`docs/ACCESSIBILITY.md`](./docs/ACCESSIBILITY.md): what axe checks and how to run it.

To report a vulnerability, see [`../SECURITY.md`](../SECURITY.md).

## Stack

- **Backend:** Python 3.11 or 3.12, FastAPI, Pydantic 2, SQLAlchemy 2 (async), Alembic, uv, ruff.
- **Frontend:** Next.js 15, React, TypeScript (strict), Tailwind, pnpm.
- **Storage:** PostgreSQL everywhere, development and tests included.
- **Deploy:** Docker and Docker Compose behind a reverse proxy.

## Working on sane-core itself

```bash
git clone https://github.com/tortu-community/sane.git
cd sane/core
cp .env.example .env
# fill in SECRET_KEY and CONNECTIONS_MASTER_KEY as the comments there say,
# or set SECRETS_PROVIDER=1password to read them from 1Password
./scripts/dev.sh
```

Open `http://localhost:3000`, register and sign in. The full walk-through is
[`docs/SETUP.md`](./docs/SETUP.md).

## Guides

| Guide | What it covers |
|---|---|
| [`docs/BUILDING_ON_SANE.md`](./docs/BUILDING_ON_SANE.md) | Build a new app with `sane init` |
| [`docs/REFACTORING_ONTO_SANE.md`](./docs/REFACTORING_ONTO_SANE.md) | Move an existing app onto Sane |
| [`docs/SETUP.md`](./docs/SETUP.md) | Local development for sane-core |
| [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md) | How the pieces fit |
| [`docs/DATA_MODEL.md`](./docs/DATA_MODEL.md) | Sane's tables and how an app's own tables sit beside them |
| [`docs/PLUGIN_DEV.md`](./docs/PLUGIN_DEV.md) | Building a plugin |
| [`docs/APP_CONTRACT.md`](./docs/APP_CONTRACT.md) | The manifest and API that let Sane apps find each other |
| [`docs/DEMO.md`](./docs/DEMO.md) | Demo mode |
| [`docs/TRANSLATIONS.md`](./docs/TRANSLATIONS.md) | Adding and rewording strings |
| [`docs/BACKUPS.md`](./docs/BACKUPS.md) | Backups, the restore test and recovery |
| [`docs/RELEASING.md`](./docs/RELEASING.md) | How a release is cut |
| [`DEPLOY.md`](./DEPLOY.md) | Putting a Sane app on a server |

Design decisions are recorded in [`docs/adr/`](./docs/adr).

## Built on Sane

| App | What it is |
|---|---|
| [Bugout](https://github.com/tortu-community/bugout) | A wildfire and evacuation-zone map for the Spokane area ([bugout.report](https://bugout.report)) |
| [Stax](https://github.com/tortu-community/stax) | A household work app: jobs with a dollar value for family and hired crew |

## Licence

Apache License 2.0. See [`LICENSE`](./LICENSE) and [`NOTICE`](./NOTICE).
