# secrets-bitwarden

**Package**: `sane-secrets-bitwarden` 0.1.0, entry point `bitwarden` (group `sane.secrets`)
**Licence**: Apache-2.0 (this package; the `bws` CLI it calls has its own licence, below)

A Sane secrets provider for [Bitwarden Secrets Manager](https://bitwarden.com/products/secrets-manager/).
The app's keys are secrets in one Secrets Manager project, and the app starts
under `bws run`, which fetches the project's secrets and hands them to the
app in its environment. No value is written to disk or put on a command line
by Sane.

Each secret's **name** is the environment variable it becomes: `SECRET_KEY`
in `.env.example` is the secret named `SECRET_KEY` in the project.

## Turn it on

1. Install the `bws` CLI (Bitwarden's install script, `cargo install bws --locked`,
   or a release binary: <https://bitwarden.com/help/secrets-manager-cli/>).
2. Install the plugin into the app's git-ignored plugin folder:

   ```bash
   python3 -m pip install --target .sane/secrets \
     "sane-secrets-bitwarden @ git+https://github.com/tortu-community/sane#subdirectory=plugins/secrets-bitwarden"
   ```

3. Pin it in the app's `pyproject.toml` (the runner refuses an unpinned plugin):

   ```toml
   [tool.sane.secrets]
   bitwarden = "0.1.0"
   ```

4. In `.env`: `SECRETS_PROVIDER=bitwarden` and `BWS_PROJECT_ID=<project id>`.
5. `scripts/with-secrets.sh --check` says what's still missing, without
   showing any value.

## Settings

| Setting | Where | Meaning |
| --- | --- | --- |
| `BWS_PROJECT_ID` | `.env` or environment | The project to read. Required, so `bws run` injects one project, not everything the machine account can read. |
| `BWS_SERVER_URL` | `.env` or environment | A self-hosted or EU server. Optional; `bws` reads this variable itself. |
| `BWS_ACCESS_TOKEN` | **calling environment only** | The machine account's access token. `check()` flags it if it's written in `.env`. |

A template hint pins a key to one secret by ID: `STRIPE_KEY=   # bws: <secret id>`.
Because `bws run` names variables by the secret's name, `check()` makes sure
that secret is named `STRIPE_KEY`.

## Sign-in

Secrets Manager has no interactive login: every machine, laptop or server,
uses a machine account's access token.

- **Laptop**: create a machine account with read access to the dev project,
  make an access token, and export `BWS_ACCESS_TOKEN` in your shell (or load
  it from your password manager per shell). Don't write it in `.env`.
- **Server**: a separate machine account per environment, read-only on the
  prod project; set `BWS_ACCESS_TOKEN` in the service unit
  (`Environment=` / `EnvironmentFile=` outside the repo) or the CI secret store.

`bws` keeps an encrypted sign-in state file in `~/.config/bws/state` to cut
down on logins. It holds no secret values. A revoked token can keep working
until that session expires; delete the state file to force a new sign-in
(`state_opt_out` in `~/.config/bws/config` turns it off).

## What it supports

| Member | | |
| --- | --- | --- |
| `references` | yes | `bws://<project>/<KEY>`, or `bws://<project>/id/<secret id>` with a hint. No subprocess. |
| `check` | yes | `bws` on PATH, the token in the calling environment and not in `.env`, `BWS_PROJECT_ID` set, key names usable as variables, and which required keys are missing from the project, duplicate names (which `bws run` refuses) and hinted IDs whose name doesn't match. |
| `launch` | yes | `bws run --project-id <id> -- exec <command>` (below). |
| `resolve` | yes | Values for the given keys, in memory. |
| `list` | yes | Secret names and `revisionDate`; values are dropped. |
| `store`, `retire` | **no** | See below. |

`bws secret list` prints every value along with the names; there is no
names-only listing. `check()`, `resolve()` and `list()` read that output from
a pipe, parse it in memory and keep only what they return (names for `check`
and `list`).

### Why there is no `store()`

`bws secret create <KEY> <VALUE> <PROJECT_ID>` takes the value as a positional
argument, and `bws secret edit <ID> --value <VALUE>` as a flag. Neither reads
stdin or a file (checked in the CLI's argument definitions, `bws/src/cli.rs`).
A value on a command line is visible to other processes (`ps`), so Sane won't
write through `bws`.

The Secrets Manager API isn't an alternative here either: values are
encrypted on the client with keys derived from the access token, so a client
has to implement Bitwarden's encryption. That means the Bitwarden SDK (Rust,
with language bindings under the same licence), which a standard-library-only
provider can't use. Add and change secrets in the Bitwarden web app, or with
`bws` by hand where a command line is acceptable to you.

## Honest limits

- **Values end up in the app's environment**, as with `op run`: any process
  that can read `/proc/<pid>/environ` as that user can read them.
- **`bws run` injects every secret in the project**, not only the keys in
  `.env.example`, and its values override variables already set, including
  ones you gave in `.env`. Keep one project per app and environment.
- `bws run` joins its arguments into one line for `sh -c` (PowerShell on
  Windows). The provider quotes each argument for a POSIX shell and starts
  the command with `exec` so the app replaces that shell. On Windows the
  arguments are passed unquoted; keep them free of spaces and shell
  characters there.
- Names that aren't valid POSIX variable names are still set by `bws`, but
  many programs can't read them; `check()` flags keys like that.

## Credits

- [`bws`, the Secrets Manager CLI](https://bitwarden.com/help/secrets-manager-cli/),
  part of the [Bitwarden SDK](https://github.com/bitwarden/sdk-sm), under the
  **Bitwarden Software Development Kit License Agreement**. That is not an
  OSI open-source licence: it limits use to applications for Bitwarden, and
  bars modifying or redistributing the SDK. This package only calls the
  installed CLI and contains none of Bitwarden's code.
- Layout, tests and stand-in CLI follow `plugins/secrets-sops`; checked with
  `plugins/secrets-kit`.

**New here:** argument quoting for `bws run`'s shell, and a `check()` that
reports missing and duplicate secrets by name without ever printing a value.
