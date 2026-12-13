# Prior Art

Sane is built on other people's open-source work. This page credits the
projects it depends on, copies from, or borrows ideas from, and says plainly
which parts, if any, are new.

Licences and full notice texts are in [`THIRD_PARTY_NOTICES`](../THIRD_PARTY_NOTICES)
(written by `scripts/licenses.py`). This page is the readable credit list, not
the legal one.

Last reviewed: December 2026, at 26.00.279.

## Code copied in

These files came from other projects and keep their own licence. Each is
listed under "Bundled third-party files" in `THIRD_PARTY_NOTICES`.

| What | From | Licence | Where |
|---|---|---|---|
| 13 UI components (avatar, badge, button, card, dialog, dropdown menu, input, label, select, switch, table, textarea) and the `cn()` helper | [shadcn/ui](https://github.com/shadcn-ui/ui), generated with its CLI | MIT | `core/ui/src/components/ui/`, `core/ui/src/lib/utils.ts`, notice in `core/ui/NOTICE` |
| Spec, plan and tasks templates, scripts and agent skills in every `.specify/` folder; `sane init` writes the templates into each new app | [GitHub Spec Kit](https://github.com/github/spec-kit) | MIT | `.specify/`, `cli/sane_cli/templates/speckit/`, notice in `cli/NOTICE` |
| The job queue's database schema, copied unchanged | [procrastinate](https://github.com/procrastinate-org/procrastinate) 3.12.0 | MIT | `core/backend/sane_core/alembic/sql/` |
| 39,329 common passwords refused at sign-up and password change | [SecLists](https://github.com/danielmiessler/SecLists) (Mark Burnett's data set) | MIT | `core/backend/sane_core/auth/data/` |

## Libraries Sane runs on

### Backend (`core/backend`)

| Project | Licence | What Sane uses it for |
|---|---|---|
| [FastAPI](https://fastapi.tiangolo.com) and Starlette | MIT, BSD-3-Clause | The web framework |
| [Uvicorn](https://www.uvicorn.org) | BSD-3-Clause | The server |
| [Pydantic](https://docs.pydantic.dev) and pydantic-settings | MIT | Request and response models, settings |
| [SQLAlchemy 2](https://www.sqlalchemy.org) | MIT | Database access, including the single tenant-scoped read |
| [Alembic](https://alembic.sqlalchemy.org) | MIT | Migrations, one track per Postgres schema |
| [asyncpg](https://github.com/MagicStack/asyncpg) | Apache-2.0 | Postgres driver |
| [procrastinate](https://procrastinate.readthedocs.io) on [psycopg 3](https://www.psycopg.org) | MIT; LGPL-3.0 (used unmodified) | Background jobs and the scheduler on Postgres |
| [pwdlib](https://github.com/frankie567/pwdlib) with argon2-cffi and bcrypt | MIT; Apache-2.0 | Argon2id password hashes |
| [PyOTP](https://github.com/pyauth/pyotp) | MIT | Two-step sign-in codes (required for admins) |
| [Authlib](https://authlib.org) | BSD-3-Clause | Google and Microsoft sign-in |
| [PyJWT](https://github.com/jpadilla/pyjwt) and [cryptography](https://cryptography.io) | MIT; Apache-2.0 or BSD-3-Clause | Signed tokens, encrypted stored credentials |
| [nh3](https://github.com/messense/nh3) (Rust ammonia) | MIT | HTML sanitizing |
| [slowapi](https://github.com/laurentS/slowapi) and [secure](https://github.com/TypeError/secure) | MIT | Rate limits, security headers |
| [structlog](https://www.structlog.org), asgi-correlation-id, [sentry-sdk](https://github.com/getsentry/sentry-python) | MIT or Apache-2.0 | Logs with request ids, error reports to GlitchTip or Sentry |
| [Babel](https://babel.pocoo.org) | BSD-3-Clause | Translations from `.po` files |
| [polyfactory](https://github.com/litestar-org/polyfactory) and [Faker](https://github.com/joke2k/faker) | MIT | Seeded fake data for demo mode |
| [Pillow](https://python-pillow.org) | MIT-CMU | Profile pictures, re-encoded with metadata stripped |
| [Pydantic AI](https://ai.pydantic.dev) | MIT | The Design Agent's model calls |

Plus the libraries these pull in, about 95 Python packages in all, each listed
with its licence in `THIRD_PARTY_NOTICES`.

### Screens (`core/frontend`, `core/ui`)

| Project | Licence | What Sane uses it for |
|---|---|---|
| [Next.js](https://nextjs.org) and [React](https://react.dev) | MIT | The screens |
| [Base UI](https://base-ui.com) | MIT | Accessible primitives under the components |
| [Tailwind CSS](https://tailwindcss.com), tailwind-merge, clsx, class-variance-authority | MIT, Apache-2.0 | Styling |
| [TanStack Query and Table](https://tanstack.com) | MIT | Data fetching, tables |
| [React Hook Form](https://react-hook-form.com) and [Zod](https://zod.dev) | MIT | Forms and validation |
| [Zustand](https://github.com/pmndrs/zustand) | MIT | Client state |
| [next-intl](https://next-intl.dev), [next-themes](https://github.com/pacocoursey/next-themes) | MIT | Translations, light and dark themes |
| [Serwist](https://serwist.pages.dev) | MIT | Optional installable app (PWA) |
| [MapLibre GL JS](https://maplibre.org) | BSD-3-Clause | Maps |
| [Lucide](https://lucide.dev) | ISC | Icons |
| [Geist](https://vercel.com/font) | SIL OFL 1.1 | Default typefaces |

### Command line (`cli`)

[Typer](https://typer.tiangolo.com), [Rich](https://github.com/Textualize/rich),
[Jinja2](https://jinja.palletsprojects.com), [tomlkit](https://github.com/python-poetry/tomlkit)
and [httpx](https://www.python-httpx.org). The 1Password CLI is an optional
secrets provider; it isn't bundled.

### Plugins

The maps plugin adds [Shapely](https://shapely.readthedocs.io) (on GEOS) for
point-in-zone and route checks, and uses
[OpenStreetMap](https://www.openstreetmap.org/copyright) tiles by default
(data © OpenStreetMap contributors, ODbL).

## Standards and ideas borrowed

| Idea | From | In Sane |
|---|---|---|
| Security requirements checklist | [OWASP ASVS](https://owasp.org/www-project-application-security-verification-standard/) 5.0.0, Level 1 | `core/docs/ASVS_L1.md`, tests tagged with ASVS ids |
| XSS defence | [OWASP XSS Prevention Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html) | One sanitized render path |
| Accessibility target | [WCAG 2.1 AA](https://www.w3.org/TR/WCAG21/) | axe checks in CI |
| Spec, then plan, then tasks | [GitHub Spec Kit](https://github.com/github/spec-kit) | Every feature |
| Copy-in components you own | [shadcn/ui](https://ui.shadcn.com) | `core/ui` |
| Time-sortable ids | [UUIDv7, RFC 9562](https://www.rfc-editor.org/rfc/rfc9562) | Every table |
| Framework owns the users table, app tables point at it | [Supabase](https://supabase.com/docs/guides/auth/managing-user-data) (`auth.users`) | `sane` schema plus one schema per app |
| Installed isn't the same as switched on | [Django `INSTALLED_APPS`](https://docs.djangoproject.com/en/stable/ref/applications/) | `[tool.sane.plugins]` |
| Secrets providers chosen by a switch, one interface over many stores | [Dapr secret stores](https://docs.dapr.io/developing-applications/building-blocks/secrets/), [External Secrets Operator](https://external-secrets.io), `op run` | `scripts/secrets/run.py`, [docs/SECRETS_PROVIDERS.md](SECRETS_PROVIDERS.md) |
| Encrypted values, readable names, the key kept apart | [SOPS](https://github.com/getsops/sops) (MPL-2.0, called as a command) with [age](https://github.com/FiloSottile/age); [dotenvx](https://dotenvx.com) | `plugins/secrets-sops` |
| One config naming a backend per key, many managers behind one command | [fnox](https://github.com/jdx/fnox) by jdx (MIT, called as a command) | `plugins/secrets-fnox` |
| Each manager's own CLI starts the app with its values (`op run` style) | [`bws run`](https://bitwarden.com/help/secrets-manager-cli/) (Bitwarden SDK licence, called as a command), [`infisical run`](https://github.com/Infisical/infisical) (MIT), [`ksm exec`](https://github.com/Keeper-Security/secrets-manager) (MIT), [gcloud](https://cloud.google.com/sdk) (Apache-2.0) | `plugins/secrets-bitwarden`, `secrets-infisical`, `secrets-keeper`, `secrets-google` |
| One Python API over the OS keychains | [keyring](https://github.com/jaraco/keyring) by jaraco (MIT) | `plugins/secrets-keychain` |
| Plugin discovery by entry points | [Python packaging](https://packaging.python.org/en/latest/specifications/entry-points/), as pytest and Flask use it | `sane_core/plugins/loader.py` |
| One command to start an app | `create-next-app`, `rails new` | `sane init` |
| A one-time installer, then a control command that lives with the app | [Laravel installer](https://github.com/laravel/installer) and `artisan`, `django-admin startproject` and `manage.py`, [`create-next-app`](https://nextjs.org/docs/app/api-reference/cli/create-next-app) and the project's own `next`, [copier](https://github.com/copier-org/copier) run through uvx; [uv](https://docs.astral.sh/uv/)'s `uvx` for one-shot runs | `uvx ... sane init`, each app's `bin/sane` |
| Changelog format | [Keep a Changelog](https://keepachangelog.com), [towncrier](https://towncrier.readthedocs.io) | `core/CHANGELOG.md` |

## Built and checked with

uv, hatchling, ruff, pytest, pip-audit, pnpm, TypeScript, ESLint, Vitest,
Storybook, Playwright with axe-core, gitleaks, Semgrep, Trivy, OWASP ZAP,
Dependabot and GitHub Actions.

## What's new here

We checked the parts of Sane that looked most like our own against what
already exists. None of them is new on its own. Three are combinations we
didn't find elsewhere; the rest are common.

| Feature | Closest prior art | Verdict |
|---|---|---|
| A plugin loads only when the app pins it at an exact version in its own `pyproject.toml`; the app won't start on the wrong Sane version | Django `INSTALLED_APPS`; pytest's `required_plugins`; Home Assistant's pinned integration manifests; Grafana's `grafanaDependency` | Fresh combination |
| Sane's ASVS checks ship as a pytest plugin, so each app tests the routes Sane gives it | [andifalk/asvs-testing](https://github.com/andifalk/asvs-testing) maps tests to ASVS; checklists in repos are common | Fresh combination |
| A canary conformance kit that fails a secrets provider if a value reaches a command line, a log, a check result or a file | Canary tokens; sane-cli's own plugin conformance examples | Fresh combination, small |
| Each app declares its running costs in `pyproject.toml` and serves them to a dashboard over a scoped key | [Infracost usage file](https://infracost.io/usage-file), Datadog Custom Costs, OpenCost plugins, Backstage Cost Insights | Fresh combination, small |
| Demo mode with seeded data, a banner, one-click sign-in and timed resets | [laravel-demo-mode](https://packagist.org/packages/lauroguedes/laravel-demo-mode), Odoo demo data, Backpack's demo | Already common |
| One Postgres database, one schema per app, real keys to the framework's users | Supabase `auth.users` | Already common |
| Typed, versioned extension points ("sockets") | Backstage extension points, Eclipse, pluggy | Already common |
| Translations overridable from the database | spatie/laravel-translation-loader | Already common |

What is unusual is less any one mechanism than the discipline around them: a
whole stack shipped as a pinned library instead of a copied template, with its
licences, security checklist and accessibility checks gated in CI.

## Keeping this page current

When a pull request adds a dependency, copies code in, or adds a feature we
think is new, it updates this page in the same pull request. Copied code also
gets a licence file and an entry in `BUNDLED_DATA` in `scripts/licenses.py`.
