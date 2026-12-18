# Contributing to Sane

Sane is in alpha and run by one person, so the bar is "small and clear".

- **Issues** are welcome: bugs, wrong docs, questions.
- **Small pull requests** (a fix, a doc correction, a test) are welcome.
- **Anything bigger** (a new feature, a new plugin, a change to how apps pin
  Sane): open an issue first, so we can agree on it before you write code.
- **Security problems** go through [`SECURITY.md`](SECURITY.md), never a public issue.

## Set up and run the tests

Everything you need to run sane-core locally is in
[`core/docs/SETUP.md`](core/docs/SETUP.md). The short version:

sane-core (backend, screens and UI package; needs Postgres, see SETUP.md):

```bash
cd core && ./scripts/test.sh
```

sane-cli:

```bash
uv sync --package sane-cli --group dev
uv run --package sane-cli pytest
```

Licences (no GPL or AGPL dependency; LGPL is allowed):

```bash
python3 scripts/licenses.py check
```

`python3 scripts/licenses.py notices` rewrites `THIRD_PARTY_NOTICES` when
dependencies change.

## Pull requests

- Work on a branch and open a pull request into `main`. Pull requests are
  squash-merged, so each one lands as a single commit.
- The title is the squash commit's title and starts with the next number in
  this repo's `YY.RN.CN` sequence, for example `26.00.286 docs: ...`: the
  year, the release number (`00` until the first public release) and a
  three-digit commit number. Look at the latest commit and the open pull
  requests for the next free number.
  A number used twice or skipped by mistake stays as it is; add it to
  [docs/HISTORY.md](docs/HISTORY.md#commit-numbers-that-break-the-pattern).
- The description is the squash commit's body: `* ` bullets, one short point
  per line.
- A change to sane-core adds a changelog fragment in `core/changes/` instead
  of editing `core/CHANGELOG.md`; see
  [`core/changes/README.md`](core/changes/README.md).
- CI must be green. Every pull request runs the security scans (gitleaks,
  Semgrep, pip-audit, pnpm audit), plus the checks for whatever it touches.
- Never commit secrets. `.env` files stay out of git; use made-up values in
  tests.

## How the repo fits together

- **Sane** is the platform as a whole. **sane-core** is the runtime library;
  "core" means sane-core and nothing else. **sane-cli** installs the `sane`
  command.
- An app never contains a copy of Sane. It lists sane-core as a pinned
  dependency, and its own business logic lives in its **domain** folder
  (`backend/app/domain/`), never in a folder called `core`.
- `core/` is not a Python package at its root: the package is `core/backend`,
  with the Next.js frontend (`core/frontend`) and the shared components
  (`core/ui`) beside it.
- A plugin joins the uv workspace when it grows a `pyproject.toml`. Each
  plugin's README names the sane-core socket it fills, or none.
- `cli/` was `base/` (the `sane-base` package) until December 2026, and the
  separate `sane-boot` package became `sane boot`. Apps scaffolded before the
  rename carry `sane_base_version` in their `[tool.sane]` manifest;
  `sane doctor` still reads it.

## CI

Every workflow sits in `.github/workflows/`. `cli.yml` checks the CLI,
`core.yml` checks sane-core's backend, frontend, licences and Docker builds,
and `core-security.yml` scans every pull request and push and runs weekly.
`release.yml` builds sane-core on a `core/v*` tag and sane-cli on a `cli/v*`
tag, after a security gate (for sane-core it also scans both Docker images
with Trivy), and publishes them to PyPI.
Deploys don't run from this repository; they go through a separate,
reviewed operations repository.
`ci-backend.yml`, `ci-frontend.yml`, `ci-licenses.yml`, `sec-continuous.yml`
and `sec-release.yml` are reusable workflows that sane-core and the apps built
on Sane both call; see
[`core/docs/BUILDING_ON_SANE.md`](core/docs/BUILDING_ON_SANE.md).

## Versions

Each component is tagged on its own (`core/vX.Y.Z`, `cli/vX.Y.Z`,
`ui/vX.Y.Z` for `@tortu-ai/sane-ui` on npm). Apps pin a
package version, never this repository. Releases are listed on the
[Releases page](https://github.com/tortu-community/sane/releases), and what changed
is in [`core/CHANGELOG.md`](core/CHANGELOG.md) and
[`cli/CHANGELOG.md`](cli/CHANGELOG.md).

By contributing you agree that your work is licensed under
[Apache-2.0](LICENSE), like the rest of Sane.
