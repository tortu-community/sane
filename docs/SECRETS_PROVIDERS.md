# Secrets providers

Every Sane app lists the keys it needs in `.env.example` and starts its
commands through `scripts/with-secrets.sh`. The `SECRETS_PROVIDER` switch in
`.env` says where the values come from. Two providers ship with every app, and
more are plugins you install and pin.

| Provider | Package | Plain text on disk | Status |
|---|---|---|---|
| `env` | built in | yes (`.env`) | ships in every app |
| `1password` | built in | no | ships in every app |
| `sops` | [`sane-secrets-sops`](../plugins/secrets-sops/) | no (encrypted file) | plugin |
| `fnox` | [`sane-secrets-fnox`](../plugins/secrets-fnox/) | no (daemon off, sync cache and `as_file` refused) | plugin; a bridge to about 25 managers through [fnox](https://fnox.jdx.dev) |
| `bitwarden` | [`sane-secrets-bitwarden`](../plugins/secrets-bitwarden/) | no | plugin; Bitwarden Secrets Manager through `bws`; read-only |
| `google` | [`sane-secrets-google`](../plugins/secrets-google/) | no | plugin; Google Cloud Secret Manager through `gcloud` |
| `keychain` | [`sane-secrets-keychain`](../plugins/secrets-keychain/) | no | plugin; the signed-in person's OS keychain through Python `keyring` (installed with it); laptops only |
| `infisical` | [`sane-secrets-infisical`](../plugins/secrets-infisical/) | no (the CLI keeps its own offline copy) | plugin; Infisical through its CLI; read-only for now |
| `keeper` | [`sane-secrets-keeper`](../plugins/secrets-keeper/) | no | plugin; Keeper Secrets Manager through `ksm`; read-only; not live-tested ([below](#live-tests)) |

Check that a provider is ready, without seeing any value:

```sh
scripts/with-secrets.sh --check
```

It names the provider and where it came from, whether it keeps values in plain
text on disk, which optional members it has, and any problem (signed out, a
missing item, a key file in the wrong place). `sane doctor` knows a pinned
plugin by name.

## Turn on a plugin

Installed is not switched on. A plugin runs only when the app pins it at its
exact version, the same rule as `[tool.sane.plugins]`.

1. Install it where the runner looks (below). On a laptop or a server:

   ```sh
   python3 -m pip install --target .sane/secrets \
     "sane-secrets-sops @ git+https://github.com/tortu-community/sane@<tag>#subdirectory=plugins/secrets-sops"
   ```

   `.sane/secrets/` is git-ignored in new apps. These packages aren't on PyPI
   yet.
2. Pin it in the app's `pyproject.toml` (the root one, or `backend/` in an app
   made by `sane init`):

   ```toml
   [tool.sane.secrets]
   sops = "0.1.0"
   ```

3. Set `SECRETS_PROVIDER=sops` in `.env`, plus that provider's own settings
   (its README lists them).

The runner stops with one line if the switch names a plugin that isn't
installed, isn't pinned, or is pinned to another version.

Where the runner looks, first match wins: a module in
`scripts/secrets/providers/` (that's where `env` and `1password` live, and a
one-off custom provider can too), then plugins in `$SANE_SECRETS_PATH`,
`.sane/secrets`, the app's `.venv` and `backend/.venv`, then the Python that
runs the runner. The runner is standard library only and runs under plain
`python3`, so a provider package keeps to the standard library where it can.

## Interface version 1

A provider is a class found through the `sane.secrets` entry point group:

```toml
[project.entry-points."sane.secrets"]
sops = "sane_secrets_sops:SopsProvider"
```

| Member | Required | What it does | Never |
|---|---|---|---|
| `name` | yes | The switch value |  |
| `api = 1` | yes | Interface version; the runner refuses a newer one |  |
| `writes_to_disk` | yes | `True` if values sit in a file in plain text |  |
| `settings_keys` | no | Its own settings (e.g. `SOPS_FILE`), read from the environment or `.env` and never treated as secrets |  |
| `references(keys, settings)` | yes | Where each key lives | Run anything, fetch values |
| `launch(keys, settings, command)` | yes | Extra environment and the command to exec | Write values to disk or put them in a command line |
| `check(keys, settings)` | yes | A list of problems; empty means ready | Return or print values |
| `resolve(refs, settings)` | no | Values in memory |  |
| `list(settings)` | no | Names and dates, never values |  |
| `store(name, value, settings)` | no | Save a value; it travels on stdin or in memory | Take the value as an argument |
| `retire(name, settings)` | no | Disable or archive the old value after a rotation |  |

`keys` are the template's secrets that are still empty: each has `.key`,
`.optional`, `.hints` and `.hint(prefix)`, which reads a provider's own hint
from `.env.example` (`API_KEY=   # bws: <secret id>`). `settings` holds the
template's settings, the provider's `settings_keys`, and `SECRETS_ROOT`, the
app root, which is never passed on to the command. Members are called with
keyword arguments. A module that only has the older
`prepare(keys, settings, command)` still works as its `launch`.

### Rules every provider follows

- No value in a command line, a log, an error message, `check()` output or a
  file. Errors are secret-free summaries.
- Values travel in memory or on stdin.
- Tests use stand-in CLIs, never a real credential.

The conformance kit, [`sane-secrets-kit`](../plugins/secrets-kit/), checks
these rules with a canary value: it fails a provider if the canary reaches a
command line, a log record, stdout or stderr, a check result or a written
file, if `references()` runs anything, or if nothing is fetched at all. Every
provider in this repo runs it in its own tests, and a third-party provider can
too.

### Live tests

CI runs every provider against stand-in CLIs only.
[`scripts/live-secrets-providers.py`](../scripts/live-secrets-providers.py)
runs them against real accounts: for each provider that's installed and
signed in, it makes one throwaway secret with a random dummy value, runs the
runner and the plugin against it as an app would (`--check`, launch, a missing
key, and `resolve`, `list`, `store` and `retire` where the plugin has them),
then deletes it. It prints no value, only SHA-256 digests.

```sh
uv run scripts/live-secrets-providers.py
```

A provider counts as supported once it has passed a live test.

- **Keeper:** built and passes the conformance kit, but not tested against a
  live account, because no maintainer has a Keeper Secrets Manager account. If
  you have one, run `SANE_LIVE_KEEPER=1 SANE_LIVE_ONLY=keeper uv run
  scripts/live-secrets-providers.py` and open an issue with the results it
  saves. They hold no values.

### The honest limit

`launch()` ends with the values in the command's environment, as `op run`
does today, and Docker Compose passes them into containers, where
`docker inspect` on the host can show them. Taking them out of the environment
needs a settings source that asks the manager directly from inside the app.
That's a later step.

## Borrowed and new

- **Borrowed:** entry-point discovery and the exact-pin gate (Sane's own
  `sane.plugins`); "what to fetch" kept apart from "where it lives"
  ([External Secrets Operator](https://external-secrets.io)); one API over
  swappable stores ([Dapr secret stores](https://docs.dapr.io/developing-applications/building-blocks/secrets/));
  wrapping a command and injecting values (`op run`, `doppler run`,
  `infisical run`, `bws run`, `ksm exec`, `fnox exec`); secret references
  (1Password).
- **New here:** `.env.example` as the one list of keys every provider reads;
  the `writes_to_disk` flag that `--check` and `sane doctor` show; the canary
  conformance kit; and rotation members (`store`, `retire`) that the secrets
  board and a later tortu-mcp rotate tool can share.
