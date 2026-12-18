# Changelog

All notable changes to **sane-cli** (formerly **sane-base**) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
(breaking-change definition per ADR_S0001: removing/renaming a CLI subcommand,
manifest field, or contract surface is MAJOR).

## [Unreleased]

### Added

- **AI is a choice at `sane init`, off by default.** A new question (and
  `--ai none|local|anthropic|openai`, with `--ai-url` / `--ai-model` for a
  local server) explains each option: a model server you run yourself (free,
  private; links the guide at https://sane.build/local-ai), or an Anthropic or
  OpenAI API key, billed per token. Choosing AI makes the app depend on
  `sane-core[ai]` and adds an AI block to `.env.example`; the API key is asked
  for with the other secrets and stored where they are, never shown. It also
  says why there is no Claude or ChatGPT plan sign-in.
- **Secrets provider plugins.** The secrets runner every app gets
  (`scripts/secrets/run.py`) now drives providers through interface version 1
  (`references`, `launch`, `check`, and optional `resolve`, `list`, `store`,
  `retire`) and finds plugins through the `sane.secrets` entry point group.
  A plugin runs only when the app pins its exact version in
  `[tool.sane.secrets]`. The built-in `env` and `1password` providers gained
  `check()`, and old `prepare()`-only providers still work. See
  `docs/SECRETS_PROVIDERS.md`.
- **`scripts/with-secrets.sh --check`** says whether the provider is ready
  (signed in, items present, key files in the right place) without showing a
  value.
- **`sane doctor`** knows a provider pinned in `[tool.sane.secrets]`.
- **fnox bridge provider** (`plugins/secrets-fnox`, `SECRETS_PROVIDER=fnox`):
  hands the app's keys to [fnox](https://fnox.jdx.dev) by jdx (MIT), which
  reaches about 25 secrets managers. Sane runs it with its daemon off and
  refuses keys that would keep a copy on disk (sync cache, `as_file`).
- **Five native providers**, each a pinned plugin: Bitwarden Secrets Manager
  (`bitwarden`, through `bws run`), Google Cloud Secret Manager (`google`),
  the OS keychain (`keychain`, through Python `keyring`; laptops only),
  Infisical (`infisical`) and Keeper Secrets Manager (`keeper`, through
  `ksm exec`). Bitwarden, Infisical and Keeper are read-only for now.
- New apps git-ignore `.sane/secrets/`, where provider plugins are installed.
- **`sane init` is Sane's installer, and each app gets `bin/sane`.** Run
  once with `uvx --from "git+https://github.com/tortu-community/sane#subdirectory=cli"
  sane init my-app`, nothing stays installed. The new `bin/sane` in every app
  runs the exact sane-cli that made it (the commit a git install recorded, or
  the `cli/v<version>` tag) through uvx; `SANE_CLI_SPEC` overrides it. At the
  end of a one-shot run on a terminal, `init` offers to install `sane` for the
  whole machine (default no; skipped when another `sane` is on the PATH), and
  `--install-cli` / `--no-install-cli` decide without asking. The split follows
  the Laravel installer and `artisan`, `django-admin` and `manage.py`, and
  `create-next-app`.

### Changed

- **`sane init` no longer falls back to `.env`.** A run with no terminal and
  no `--secrets` stops with exit 2 and names both choices (`--secrets
  1password --op-vault <id>`, or `--secrets env`), and writes nothing. Scripts
  that relied on the old default need `--secrets env` added. The prompt has no
  default either: Enter alone asks again.
- **Choosing `.env` shows a plain warning** (every key in plain text in the
  app folder, readable by backups, sync tools, coding agents and anyone with
  the folder) and, at the prompt, asks for a yes before going on.

## [2.0.0] — tagged `cli/v2.0.0` when this branch merges

### Changed (BREAKING — the MAJOR bump under ADR_S0001)

- **sane-base is now sane-cli, and the command is `sane`.** The package moved
  from `base/src/sane_base/` to `cli/sane_cli/` (no `src/` layer); the import
  name is `sane_cli`; the console script `sane-base` is replaced by `sane`
  (`sane init`, `sane boot`, `sane doctor`, `sane upgrade`, `sane set-hostname`,
  `sane new-plugin`). Error and env names follow (`SaneCliError`, `SANE_CLI_*`).
- **Manifest field `sane_base_version` is now `sane_cli_version`.** New
  scaffolds write the new name. Reading still accepts `sane_base_version`
  (mapped to `sane_cli_version`, never flagged as an unknown key), so existing
  apps stay doctor-clean.
- **The standalone sane-boot package is gone.** `sane boot` (formerly
  `sane-base boot`) is the one onboarding path. The durability notice that only
  the standalone package had now runs inside `sane boot`'s closing step,
  calling the doctor's `persistence-durable` check directly (WARN-only).
- **New apps get `backend/app/domain/` and `backend/app/adapters/`** in the
  scaffold, so an app's own logic has a named home that isn't `core`.
- CI moved to the repo root (`.github/workflows/cli.yml`); the nested
  `base/.github/` workflow never ran inside the monorepo.
- **The secrets template is `.env.example` at the app root** (was
  `config/env.example`; the `config/` folder is gone). It lists every key, with
  a `SECRETS_PROVIDER` switch: `env` (values in the git-ignored `.env`) or
  `1password` (fetched through the op CLI, a service account on servers, from
  items named `<app>-<APP_ENV>-<key>`). New apps get `scripts/with-secrets.sh`
  and `scripts/secrets/`, and `scripts/dev.sh` runs the backend through it.
  `sane set-hostname` rewrites either location.

### Added

- **`sane init` asks where secrets live** (a `.env` file or 1Password), then
  writes `.env` and walks through each secret: values are typed hidden and
  signing keys can be generated, or, for 1Password, it lists the items to
  create and can check the vault for them. Non-interactive: `--secrets env|1password`
  (default `env`, signing keys generated) and `--op-vault`.
- **Doctor check `secrets-template`**: WARN when the template is missing or
  still at `config/env.example`, when `.env` isn't git-ignored, or when `.env`
  names an unknown provider or 1Password without a vault.

- **`sane-base new-plugin <plugin-id>`** — one cheap command that scaffolds a
  **registered, conformant-by-construction** Sane plugin (Phase 0 item E; the
  sanctioned A2 path the Conformance Contract requires). Renders a plain pip
  distribution declaring one `sane.plugins` entry point (host-discoverable, no
  rogue process), a public API surface (`__init__.__all__`) over private
  internals (`_internal.py`), a stub `core/publish` fulfiller verified by
  `assert_fulfills`, and a `CONFORMANCE.md`. Render-only (no installs/network/
  git), all-or-nothing with rollback. Templates in
  `src/sane_base/templates/plugin/`; paired reference example plugins (a
  conformant one + a deliberately non-conformant one for the Crucible D gate)
  in `tests/fixtures/plugin_examples/`.

### Fixed

- **`manifest-contract` failed apps that carry `sane_base_version`.** The legacy
  name now counts as the field, and its version isn't compared with this CLI's.

### Removed

- **The unused spec-kit copy at `cli/templates/spec-kit/`.** Nothing read it;
  `sane init` lays down `sane_cli/templates/speckit/`, which stays.

### Docs

- **Charter and constitution renamed** to sane-cli: `charter/sane-cli-definition.yaml`
  (was `sane-base-definition.yaml`) and `.specify/memory/constitution.md`. Names only;
  no principle changed. The Portfolio Constitution that `sane init` installs now
  names the flat `plugins/<id>/` layout in place of `sane-plugins/core/` and
  `sane-plugins/companion/`.

_Next up: `dev-server` + `sync-migrations`._

## [1.0.0] — 2026-07-12

First stable release — the "sane v1.0 closeout" gate (Doug bless 260712),
cut jointly with sane-core v1.0.0. Everything shipped on the 0.1.x line
since 0.1.0 lands here.

### Added

- **`sane-base set-hostname <new-hostname>`** — guarded production-hostname
  rename (CLI half of the set-hostname feature brief, 2026-07-12). Validates
  with the same RFC-1123 rule as `init`, refuses on a dirty git tree,
  re-templates every landing spot of `production_hostname` (manifest,
  `config/env.example`, `deploy/docker-compose.prod.yml`, backend config/CORS,
  frontend page, READMEs; live `.env` only behind `--include-env`), makes one
  clean commit (`--no-commit` to skip), and prints the operator checklist:
  DNS, TLS reissue, reverse-proxy rule, OAuth redirect URIs, peers holding
  the old manifest URL.
- **Sane App Contract endpoints in the scaffold** (shipped in tag v0.1.1):
  manifest + plugins endpoints, the `SANE_HUB_ENABLED` flag, `--name` for
  `websites/prime`-style targets, and a NODE_ENV-proof smoke script —
  keystone hardening, smoke-proven end to end.

### Changed

- **Substrate pin is now sane-core 1.0.0** (`SANE_CORE_PIN`): fresh scaffolds
  pin the sane-core v1.0.0 release cut in the same gate. The pin walked
  0.4.0 → 0.6.0 → 1.0.0 during the pre-release window; the 0.6.0 step tracked
  the sane-core internal package rename `app` → `sane_core` (sane-dev/6),
  which lets a scaffolded app own its own top-level `app` package while
  importing the substrate as `sane_core` — the two no longer collide. Golden
  fixtures re-baked at the release pin.
- **`init` and `doctor` matured to stable surfaces** through the 0.1.x line:
  atomic staged scaffolds with rollback (including the SIGINT kill-tree
  guarantees), manifest verification, and doctor's pin/contract checks are
  now covered by the v1.0 compatibility promise (ADR_S0001 semver rules).

### Fixed

- **Erratum — 0.1.0 → 0.1.1 version-string drift**: tag v0.1.1 shipped with
  `__version__` still reading `"0.1.0"` (the string was never bumped for that
  tag), so `sane-base --version` and scaffold provenance under-reported by one
  patch level. Corrected as of this release; the version string and tag now
  agree at 1.0.0.

## [0.1.0] — 2026-07-04

### Fixed

- **Ctrl-C mid-install no longer hangs `init`** (caught by the SIGINT e2e
  test, T040): installers now run in their own session
  (`start_new_session=True`), so the operator's SIGINT reaches only the CLI;
  on abort the CLI SIGKILLs the installer's whole process group —
  grandchildren included — so pipes close, the guard rolls the target back
  to empty, and the partial-scaffold prohibition holds even under Ctrl-C.

### Changed

- **Substrate pin bumped to sane-core 0.3.0** (`SANE_CORE_PIN`), tracking the
  Sane App Contract rename: the scaffolded `registered_apps` migration snapshot
  now carries the `SANE_APP` app_type enum value (revision ids unchanged), and
  the scaffolded health endpoint docstring cites the Sane App Contract.
- **Portfolio Constitution template generalized** for redistribution: no product
  roster — principles are phrased for distributions generically; Principle I.5
  names the Sane App Contract (`/api/v1/sane/*`, `/.well-known/sane-manifest.json`,
  `/.well-known/sane-public-key`); the env-var rule references `SANE_MODEL_*`
  only (distribution-prefixed substrate aliases are not supported).
- Docs/spec/test example values neutralized (`demo` / `demo.example.com`).
- Golden fixtures re-baked against the updated templates.
- **Substrate pin bumped to sane-core 0.4.0** (`SANE_CORE_PIN`), the plugin-host
  release: MVP-scaffolded apps now install the plugin host + socket registry.
  Additive upstream release — no template contract changes beyond the version
  cites; golden fixtures re-baked at the new pin.

### Added

- `sane-base init <app>` — scaffolds a canonical Sane app (backend FastAPI shell,
  Next.js 15 frontend, config/deploy/scripts/docs, Spec-Kit baseline with the
  Portfolio Constitution) pinned to a specific sane-core release; writes the
  five-field `[tool.sane]` manifest; snapshots foundational Alembic migrations;
  installs dependencies (uv/pnpm); configures the `<prefix>.localhost` dev-server
  pattern (mkcert best-effort, HTTP fallback); verifies hello-world boot.
  All-or-nothing: any failure leaves the target directory empty (ADR_S0002 §3).
- `sane-base upgrade --check` — flag phase: best-effort GitHub-Releases CHANGELOG
  delta with BREAKING/SECURITY emphasis; 24h response cache; graceful offline
  degradation (exit 0); honors `GITHUB_TOKEN`.
- `sane-base upgrade` — verify phase: version-keyed uv scratch venvs under
  `~/.sane/venvs/`, substrate + app suite execution, Alembic migration delta,
  Markdown + front-matter report at `.sane/verify-reports/<timestamp>.md`.
  Exit codes distinguish clean (0) / failures found (3) / could-not-run (1).
  Never bumps the manifest pin — adoption stays a human edit + commit (ADR_S0001 §2).
- `sane-base doctor` — five-check health table (manifest-present, manifest-schema,
  manifest-contract, plugin-compat, dev-server) with actionable next steps;
  CI-gateable exit code.
- License: Apache-2.0 with NOTICE, per ADR_S0001 §4 (repo and scaffolded apps).
- Release gate: full e2e suite green (7/7, T040) before tagging; wheel published
  to GitHub Releases.
