# demo-app

A Sane-based app, scaffolded by [sane-cli](https://github.com/tortu-community/sane/tree/main/cli)
2.0.0 against [sane-core](https://github.com/tortu-community/sane/tree/main/core)
1.0.0.

| | |
|---|---|
| App prefix | `demo` |
| Dev URL | https://demo.localhost (HTTP fallback if no local cert) |
| Production | https://demo.example.com |
| Substrate pin | sane-core 1.0.0 (`[tool.sane]` in `backend/pyproject.toml`) |

## Develop

```bash
./scripts/dev.sh        # backend :8000 + frontend :3000 at demo.localhost
./scripts/test.sh       # backend pytest + frontend build gate
./scripts/security.sh   # dependency audits + substrate release check
```

## Secrets

`.env.example` lists every key the app reads; `.env` (git-ignored) is your copy.
Its `SECRETS_PROVIDER` switch says where values come from: `env` (written in
`.env`) or `1password` (fetched through the op CLI when a command starts, from
items named `demo-<APP_ENV>-<key>`). `sane init` asked which and wrote
`.env`; commands run through `scripts/with-secrets.sh`.

## Health

`bin/sane` runs the sane-cli that made this app, through uvx (needs
[uv](https://docs.astral.sh/uv/)); nothing else has to be installed.

```bash
bin/sane doctor    # manifest, plugin compat, dev-server pattern — CI-gateable
```

Add `bin/sane doctor` as a CI step: its exit code is the gate (non-zero on any
FAIL). Substrate upgrades follow flag → verify → fix → adopt:

```bash
bin/sane upgrade --check   # what's new since the pin (best-effort, mutates nothing)
bin/sane upgrade           # verify a candidate in a scratch venv, report to .sane/
# adopt = edit [tool.sane].sane_core_version by hand + commit (never automated)
```

## Layout

```
backend/    FastAPI app pinned to sane-core (manifest in pyproject.toml)
  app/domain/    your business logic, plain Python
  app/adapters/  database, mail and other outside services
  app/api/v1/    your endpoints
frontend/   Next.js 15 App Router shell (React 19, Tailwind 4)
deploy/     Docker Compose (dev + prod)
scripts/    dev.sh · test.sh · security.sh · with-secrets.sh
docs/       your docs
.env.example  secrets template: every key, no secret values
.specify/   Spec-Kit baseline + the Sane Portfolio Constitution
```

---

*A Sane Build.*
