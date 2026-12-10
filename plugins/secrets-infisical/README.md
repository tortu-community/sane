# secrets-infisical

**Package**: `sane-secrets-infisical` 0.1.0, entry point `infisical` (group `sane.secrets`)
**Licence**: Apache-2.0 (this package; Infisical's licence is below)

A Sane secrets provider for [Infisical](https://infisical.com), cloud or
self-hosted. The app's keys are secrets in one Infisical project,
environment and folder, and the app starts under `infisical run`, which
fetches them and hands them to the app in its environment. No value is put
on a command line by Sane.

Each secret's **name** is the environment variable it becomes.

## Turn it on

1. Install the `infisical` CLI (<https://infisical.com/docs/cli/overview>).
2. Install the plugin into the app's git-ignored plugin folder:

   ```bash
   python3 -m pip install --target .sane/secrets \
     "sane-secrets-infisical @ git+https://github.com/tortu-community/sane#subdirectory=plugins/secrets-infisical"
   ```

3. Pin it in the app's `pyproject.toml`:

   ```toml
   [tool.sane.secrets]
   infisical = "0.1.0"
   ```

4. In `.env`: `SECRETS_PROVIDER=infisical` and `INFISICAL_PROJECT_ID=<project id>`.
5. `scripts/with-secrets.sh --check` says what's still missing, without
   showing any value.

## Settings

| Setting | Where | Meaning |
| --- | --- | --- |
| `INFISICAL_PROJECT_ID` | `.env` or environment | The project. Required. |
| `INFISICAL_ENV` | `.env` or environment | The environment slug. Default: `APP_ENV`, mapped to Infisical's default slugs (`dev`, `prod`; `development` and `production` map too). Set it for custom slugs such as `staging`. |
| `INFISICAL_PATH` | `.env` or environment | The folder. Default `/`. |
| `INFISICAL_DOMAIN` | `.env` or environment | A self-hosted or EU instance, e.g. `https://eu.infisical.com`. Passed as `--domain`. |
| `INFISICAL_TOKEN` | **calling environment only** | A machine identity's access token (servers). `check()` flags it, and a universal-auth client secret, if written in `.env`. |

## Sign-in

- **Laptop**: `infisical login` once. The CLI keeps the login in the system
  keyring; nothing goes in `.env`.
- **Server**: a machine identity with read access to the prod environment.
  Get an access token (for example `infisical login --method=universal-auth
  --plain`, with the client ID and secret in
  `INFISICAL_UNIVERSAL_AUTH_CLIENT_ID` / `_SECRET`) and set `INFISICAL_TOKEN`
  in the service unit or CI secret store. `infisical run` uses it in place of
  a login.

`check()` doesn't demand a token, because a laptop login is enough. If the
listing fails it says which of the two to fix.

## What it supports

| Member | | |
| --- | --- | --- |
| `references` | yes | `infisical://<project>/<env><path>/<KEY>`. No subprocess. |
| `check` | yes | `infisical` on PATH, `INFISICAL_PROJECT_ID` set, the domain is a URL, no sign-in material in `.env`, key names usable (and not one of the names `infisical run` never injects: `HOME`, `PATH`, `XDG_*`, `LC_*` and a few more), and which required keys are missing from that environment and folder. |
| `launch` | yes | `infisical run --env=<env> --projectId=<id> --path=<path> [--domain=<url>] --silent -- <command>`. |
| `resolve` | yes | Values for the given keys, in memory. |
| `list` | yes | Secret names; values are dropped. |
| `store` | no | Not yet; see below. |
| `retire` | no | Not built yet. |

`infisical secrets --output json` prints values along with names; there is
no names-only listing. `check()`, `resolve()` and `list()` read it from a
pipe, parse it in memory, and keep only what they return.

### Why there's no `store()` yet

`infisical secrets set` takes `KEY=VALUE` arguments, which would put the value
in `ps`, so Sane can't use that form. The CLI also has `--file`, which reads
secrets from a `.env` or YAML file, and a named pipe could feed it a value
without a file on disk. That route hasn't been tried against a real CLI, and
Infisical's docs page for `--file` couldn't be read when this was written, so
it isn't shipped. Until then, set values in Infisical itself (its dashboard or
your own `infisical secrets set` at a terminal).

## Honest limits

- **Values end up in the app's environment**, as with `op run`.
- **`infisical run` injects every secret in that environment and folder**
  (plus imports), not only the keys in `.env.example`, and they override
  variables already set, including ones you gave in `.env`.
- **The CLI keeps its own copy of fetched secrets for offline use** under
  `~/.infisical`; Infisical's docs say `infisical logout` deletes it. That
  copy is the CLI's, not Sane's, which is why `writes_to_disk` is false;
  whether it is encrypted wasn't confirmed from the docs.
- Infisical's CLI is being reorganised (`infisical sm run` is the new name of
  `infisical run`, which still works). The flags here follow the current
  `run` docs (`--projectId`) and the long-standing `--env` / `--path` /
  `--domain`; the stand-in CLI in `tests/` pins the shape this package expects.

## Credits

- [Infisical](https://github.com/Infisical/infisical): the repository is
  **MIT (Expat)**, except the `ee` directory, which needs an Infisical
  licence (read from its README). This package only calls the installed CLI
  and contains none of Infisical's code.
- Layout, tests and stand-in CLI follow `plugins/secrets-sops`; checked with
  `plugins/secrets-kit`.

**New here:** `check()` advice that tells a signed-out laptop from a rejected
server token.
