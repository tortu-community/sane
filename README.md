<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="core/brand/sane-avatar-dark.svg">
  <img src="core/brand/sane-avatar-light.svg" alt="The Sane logo: a seed with a sprouting leaf" width="120" height="120">
</picture>

# Sane

**A sound base for web apps.** Sign-in, groups, roles, plugins, demo mode
and security checks come built in, so each app writes only what makes it different.

[![Licence: Apache-2.0](https://img.shields.io/github/license/tortu-community/sane)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/tortu-community/sane?include_prereleases&label=release)](https://github.com/tortu-community/sane/releases)
[![sane-core CI](https://github.com/tortu-community/sane/actions/workflows/core.yml/badge.svg?branch=main)](https://github.com/tortu-community/sane/actions/workflows/core.yml)

[Website](https://sane.build) · [Live demo](https://demo.sane.build) · [Docs](docs/README.md) · [Features](docs/FEATURES.md) · [Screenshots](docs/SCREENSHOTS.md) · [Changelog](core/CHANGELOG.md)

</div>

An app on Sane is a FastAPI app that calls one factory. Its own routes go in;
everything else comes from sane-core:

```python
from fastapi import APIRouter
from sane_core.main import create_sane_app

jobs = APIRouter(prefix="/api/v1/jobs")   # your app's own routes

app = create_sane_app(title="My app", extra_routers=[jobs])
# Sign-in, groups and roles, plugins, admin pages, health and demo mode come from sane-core.
```

## What it does

- **Sign-in:** email and password, Google, Microsoft and magic links, with server-side sessions and two-step sign-in required for admins.
- **Groups and roles:** every row belongs to a group and every read goes through one scoped query. Admin, member and viewer roles, plus your app's own.
- **Plugins:** optional features an admin switches on and off; off stops their routes, jobs and screens and keeps their data.
- **Demo mode:** one setting turns a copy of your app into a public demo with fake data that resets itself.
- **Checked in CI:** secret scanning, Semgrep, dependency audits, container scans, tenant-isolation tests and WCAG 2.1 AA accessibility checks. High findings block a release.

[See all features](docs/FEATURES.md)

## Quickstart

You need Python 3.11 or 3.12, [uv](https://docs.astral.sh/uv/), Node (LTS), pnpm, git and Docker (for Postgres).

Make an app. This runs Sane's installer once, straight from the repo, and leaves nothing installed. It asks for an app prefix, a production hostname and where the app's keys live:

```bash
uvx --from "git+https://github.com/tortu-community/sane#subdirectory=cli" sane init my-app
```

At the end it offers to install the `sane` command for your whole machine. The default is no: each app's `bin/sane` runs the version that made it.

Start it: Postgres in Docker, the API on :8000 and the screens on :3000.

```bash
cd my-app && scripts/dev.sh
```

Check that it's healthy and pinned:

```bash
bin/sane doctor
```

<details>
<summary>Other ways in</summary>

- **Install the `sane` command first**, then `sane init my-app`: `uv tool install "git+https://github.com/tortu-community/sane#subdirectory=cli"`, or the same with `pipx install`
- **Move an existing app onto Sane:** [`core/docs/REFACTORING_ONTO_SANE.md`](core/docs/REFACTORING_ONTO_SANE.md)
- **The full walk-through** (manifest, migrations, shared CI, upgrades): [`core/docs/BUILDING_ON_SANE.md`](core/docs/BUILDING_ON_SANE.md)
- **Work on Sane itself:** [`core/docs/SETUP.md`](core/docs/SETUP.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md)

</details>

## How it's built

Python owns the logic (FastAPI, SQLAlchemy 2, Alembic, Postgres); Next.js and React draw the screens.
An app lists sane-core as a pinned dependency, the way it lists FastAPI, and never copies Sane's code.

```text
core/      sane-core: the runtime every app installs (core/backend in Python, core/frontend in Next.js, core/ui components)
cli/       sane-cli: the `sane` command (init, doctor, upgrade, boot, set-hostname, new-plugin)
plugins/   optional plugins, one folder each; maps and costs have code, the rest are specs so far
site/      the sane.build page
docs/      docs for Sane as a whole: features, screenshots, history, credits
scripts/   repo tools, such as the licence checker
```

Apps running on Sane today: [Bugout](https://github.com/tortu-community/bugout) and [Stax](https://github.com/tortu-community/stax).

## Status

**Alpha.** sane-core 1.1 is in alpha ([releases](https://github.com/tortu-community/sane/releases)), and two apps already run on it.

- **Works today:** sign-in, two-step sign-in, groups and roles, plugins with on/off switches, demo mode, encrypted connections, background jobs, translations, audit log, data export and delete, and the `sane` command.
- **Next:** sane-core and sane-cli on PyPI, `@tortu-ai/sane-ui` on npm, code for more of the plugins, and operator commands under `sane`.

## Credits

Sane is built on other people's open-source work; [`docs/PRIOR_ART.md`](docs/PRIOR_ART.md) credits it and says what is new here.
It was co-coded with AI agents.

---

Contributing: [`CONTRIBUTING.md`](CONTRIBUTING.md) · Security: [`SECURITY.md`](SECURITY.md) · Licence: [Apache-2.0](LICENSE)

Built by [Doug Daulton](https://github.com/dougdaulton) / [Tortu](https://tortu.ai)
