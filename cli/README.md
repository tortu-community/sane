<!-- HEADER:START -->
<table><tbody><tr>
<td width="68" align="center" valign="middle">
<img src="https://github.com/Tortu-Sane.png?size=52" width="52" height="52" alt="sane-cli">
</td>
<td valign="middle"><h1>sane-cli</h1></td>
</tr></tbody></table>

---
<!-- HEADER:END -->
# sane-cli

**The `sane` command.** sane-cli is the package; `sane` is the command it
installs. `sane init my-app` lays down the canonical directory structure, writes a
manifest pinning `sane-core`, installs dependencies, configures the dev server,
and proves "hello world" boots — like `create-next-app` or `rails new`, but with
Sane's substrate→distribution discipline baked in. The same command checks an app
(`sane doctor`), verifies substrate upgrades (`sane upgrade`), onboards a repo to
the fleet (`sane boot`) and scaffolds plugins (`sane new-plugin`).

> ***A Sane Build.***

## Naming

This package was **sane-base** (command `sane-base`) until December 2026, and the
onboarding wrapper was a separate **sane-boot** package. Both are now this one
package and one command. Apps scaffolded before the rename carry
`sane_base_version` in their `[tool.sane]` manifest; `sane doctor` reads it as
`sane_cli_version`, and new scaffolds write the new name. Historical specs keep
their original paths (`specs/001-sane-base-cli/`).

## Run it once, or install it

`sane init` is Sane's installer. Run it once with uvx and nothing stays
installed:

```bash
uvx --from "git+https://github.com/tortu-community/sane#subdirectory=cli" sane init my-app
```

Every app it makes gets `bin/sane`, a small script that runs the exact
sane-cli that made the app (the git commit uvx installed, or the
`cli/v<version>` tag), through uvx. Day to day, from the app folder:

```bash
bin/sane doctor
bin/sane upgrade --check
```

`SANE_CLI_SPEC` points `bin/sane` at another sane-cli for one run.

At the end of a one-shot run on a terminal, `init` offers to install `sane`
for your whole machine (default no; skipped when another `sane` is already on
your PATH). `--install-cli` installs it without asking, `--no-install-cli`
never asks. Or install it yourself first:

```bash
uv tool install "git+https://github.com/tortu-community/sane#subdirectory=cli"
# or: pipx install "git+https://github.com/tortu-community/sane#subdirectory=cli"

sane --version    # sane-cli 2.0.0
```

The split follows the Laravel installer and `artisan`, `django-admin
startproject` and `manage.py`, and `create-next-app` and the project's own
`next`: a one-time installer, then a command that lives with the app.

Prerequisites for `init`: Python 3.11+, `git`, `uv`, `node` (LTS), `pnpm` on
PATH (`mkcert` optional — enables dev HTTPS, HTTP fallback otherwise).

## The commands

Shown as `sane`; in an app, `bin/sane` takes the same commands.

```bash
sane init myapp                 # four prompts → booting, doctor-clean app
sane init myapp --prefix my --hostname my.example.com --secrets 1password --op-vault <id>   # non-interactive/CI
sane upgrade --check            # flag phase: CHANGELOG delta, mutates nothing
sane upgrade                    # verify phase: scratch-venv suites + report
sane doctor                     # five-check health table, CI-gateable
sane set-hostname new.example.com   # guarded production-hostname rename
```

**`init <app>`** — asks four questions (app prefix, production hostname,
where secrets live: a git-ignored `.env` file or 1Password through a service
account, and whether to add AI), then scaffolds the canonical tree: FastAPI backend bootstrapped
via `create_sane_app`, Next.js frontend, deploy/scripts/docs, `.env.example`
at the root with `scripts/with-secrets.sh`, spec-kit
baseline with the Portfolio Constitution, charter directory, Apache-2.0
LICENSE + NOTICE, foundational Alembic migration snapshot, `<prefix>.localhost`
dev-server config, git repo with one starter commit — and verifies hello-world
boots before declaring success. All-or-nothing: any failure (Ctrl-C included)
leaves the target directory empty. Once the tree stands, it writes `.env`
for the secrets choice and walks through each secret (values are never shown;
signing keys can be generated), or lists the 1Password items to create.

AI is opt-in: Enter (or no `--ai` in a script) means none, and the app has no
AI code. The choices are a model server you run yourself (`--ai local`, with
`--ai-url` and `--ai-model`: Ollama, LM Studio, llama.cpp, Jan or LocalAI;
free, and prompts stay with you; guide at https://sane.build/local-ai), or an
Anthropic or OpenAI API key (`--ai anthropic`, `--ai openai`, billed per
token). Either way the app depends on `sane-core[ai]`, `.env.example` gains
`SANE_MODEL_PROVIDER`, and an API key is asked for with the other secrets and
kept where they are. There is no sign-in with a Claude or ChatGPT plan:
Anthropic's terms don't allow it in other apps, and OpenAI offers "Sign in
with ChatGPT" only to apps it has taken on as partners.

**`upgrade`** — the mechanized half of the `flag → verify → fix → adopt`
procedure (ADR_S0001). `--check` prints the CHANGELOG delta between your pin
and the latest release (BREAKING/SECURITY emphasized; best-effort offline).
Without `--check`, it builds a version-keyed scratch venv, runs the substrate
and app suites against the candidate, and writes a report to
`.sane/verify-reports/`. **It never bumps the pin** — adoption stays a human
edit + commit.

**`doctor`** — five checks (`manifest-present`, `manifest-schema`,
`manifest-contract`, `plugin-compat`, `dev-server`) rendered as a table with
a remedy for every non-OK row. Exit code gates CI:

```yaml
- name: Sane app health gate
  run: bin/sane doctor    # non-zero exit on any FAIL row
```

**`set-hostname <new-hostname>`** — the guarded rename path for the identity
`init` asked about, with GitHub-repo-rename seriousness. Validates the new
value with the same RFC-1123 rule as `init`, refuses on a dirty git tree,
re-templates every place the old hostname landed (the `[tool.sane]` manifest,
`.env.example`, `deploy/docker-compose.prod.yml`, backend config/CORS,
frontend page, READMEs — the live `.env` only behind `--include-env`), and
lands it all as one clean commit (`--no-commit` to skip). It finishes with an
operator checklist — DNS record, TLS reissue, reverse-proxy rule, OAuth
redirect URIs, peers that cached the old manifest URL — because rename scope
is identity only: none of that is automated.

### Exit codes (portfolio-stable)

| Code | Meaning |
|---|---|
| 0 | success (including best-effort `--check` that couldn't reach the feed) |
| 1 | command failed: aborted scaffold, doctor FAIL, invalid manifest, verify infrastructure failure |
| 2 | usage error (unknown command/option, invalid option value) |
| 3 | `upgrade` verify ran and found failures (fix phase needed) |

## The pin story

Scaffolds pin **sane-core 0.4.0** (the plugin-host release — new apps install
the plugin host + socket registry out of the box). The pin lands in the
five-field `[tool.sane]` manifest in `backend/pyproject.toml`
(`sane_core_version`, `app_prefix`, `production_hostname`,
`sane_cli_version`, `scaffolded_at`), and **after `init` the pin is yours**:
no sane-cli command ever mutates it. New sane-core releases are flagged and
verified by `upgrade`; the bump itself is your deliberate edit + commit.

## Guides

- [`sane-core/docs/BUILDING_ON_SANE.md`](../core/docs/BUILDING_ON_SANE.md) — build something new: install, `init` walkthrough, first boot, where to go next
- [`sane-core/docs/REFACTORING_ONTO_SANE.md`](../core/docs/REFACTORING_ONTO_SANE.md) — point an existing codebase at the base: scaffold fresh, migrate selectively into it
- The exact CLI contract: [`specs/001-sane-base-cli/contracts/cli-surface.md`](./specs/001-sane-base-cli/contracts/cli-surface.md); operator walkthrough: [`specs/001-sane-base-cli/quickstart.md`](./specs/001-sane-base-cli/quickstart.md)

## Why sane-cli exists

The substrate→distribution doctrine resolves cleanly only when distributions
are *initialized from* the substrate's canonical scaffold rather than
hand-rolled. Without it, every app builds its own bootstrap (drift
inevitable) and the dev-server pattern, manifest format, and pin-tracking
discipline have no single source of truth. Sane is "running our own framework
like a distribution; our own RHEL" — and RHEL works because there's a
canonical install. sane-cli is Sane's `dnf init`.

## Roadmap

**v0.2.0** (per ADR_S0002 §4): `sane dev-server` and
`sane sync-migrations`, plus reserved `init` flags
(`--license <spdx-id>`, `--ci github-actions`) and plugin selection prompts.
These commands do not exist at v0.1.0 — invoking them yields the standard
unknown-command usage error.

## Pointers

- [`core/`](https://github.com/tortu-community/sane/tree/main/core) in the Sane monorepo — the substrate engine sane-cli scaffolds against. Scaffolds install it from `git+https://github.com/tortu-community/sane@core/vX.Y.Z#subdirectory=core/backend`; `sane upgrade` reads the `core/v*` releases.
- [`plugins/`](https://github.com/tortu-community/sane/tree/main/plugins) in the same monorepo — scaffolded apps opt into plugins via the `[tool.sane.plugins]` pin allow-list

## Built on Sane

Distributions in active development:

| Distribution | Repo |
|---|---|
| Helm — operator-facing main control app | [Tortu-Apps/helm](https://github.com/Tortu-Apps/helm) |
| CareerForge — personal career intelligence | [Tortu-Apps/careerforge](https://github.com/Tortu-Apps/careerforge) |

Both migrate onto sane-cli scaffolds per the refactoring guide (fresh
scaffold, selective migration, old repo archived).

## License

[Apache License 2.0](./LICENSE) (with [NOTICE](./NOTICE)), per ADR_S0001 §4.
Scaffolded apps default to Apache-2.0 as well; distribution operators may swap
the license for their product afterwards.

---

*Stub created 2026-06-09 during the Sane rename pass; priority elevated 2026-06-10. Rewritten 2026-07-04 for the v0.1.0 release (7/7 e2e proven, scaffolds pinned to sane-core 0.4.0).*
<!-- FOOTER:START -->
<!--
  repo-footer HTML template
  This file is the reference source. The generator (src/generate.ts) uses
  this structure — edit here to change the layout for all repos.

  Tokens replaced at generation time:
    sane-cli       — repository name
    Scaffolding CLI for Sane-based apps     — one-line description from registry
    https://github.com/Tortu-Sane.png?size=52        — resolved image URL (static.tortu.ai or custom)
    sane-cli        — alt text for logo image
              — rendered <kbd> string, e.g. <kbd>MIT</kbd> &nbsp; <kbd>TypeScript</kbd>
           — " &nbsp;·&nbsp; ✅ CI passing" or "" if ci_badge: false
             — " &nbsp;·&nbsp; v1.2.3" or "" if version_badge: false
    Tortu Sane        — display name of owning org
    https://github.com/Tortu-Sane         — GitHub URL of owning org
-->
<br>

<table width="100%"><tbody><tr>
<td rowspan="3" width="68" align="center" valign="middle">
<img src="https://github.com/Tortu-Sane.png?size=52" width="52" height="52" alt="sane-cli">
</td>
<td><strong>sane-cli</strong> &nbsp;·&nbsp; Scaffolding CLI for Sane-based apps</td>
</tr><tr>
<td></td>
</tr><tr>
<td><sub>Part of <a href="https://github.com/Tortu-Sane">Tortu Sane</a> &nbsp;·&nbsp; <a href="https://tortu.ai">tortu.ai</a></sub></td>
</tr></tbody></table>
<!-- FOOTER:END -->
