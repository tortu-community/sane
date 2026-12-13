# secrets-fnox

**Socket**: none (secrets provider plugin, opt-in)
**Package**: `sane-secrets-fnox` 0.1.0, entry point `fnox` (group `sane.secrets`)
**Licence**: Apache-2.0 (fnox itself is MIT; see Credits)

A secrets provider that hands an app's keys to
[fnox](https://fnox.jdx.dev), one bridge to about 25 secrets managers:
1Password, Bitwarden Secrets Manager, Infisical, Doppler, HashiCorp Vault, AWS,
Google Cloud, Azure, Keeper, Proton Pass, the OS keychain, age and more.

## What it does

`fnox.toml` maps each environment variable name to a backend and says where
the value lives there (an item reference, or age ciphertext). It holds no
plain values and can be committed. When the app starts through
`scripts/with-secrets.sh`, this provider wraps the command as

```
fnox --config <app>/fnox.toml --no-daemon [--profile P] exec --only KEY1,KEY2 -- <command>
```

with `FNOX_DAEMON=off` in fnox's environment. fnox fetches only the keys
`.env.example` lists (`--only`), and starts the command with them in its
environment. No value passes through Sane, a command line or the disk.

fnox signs no one in. Each backend uses the login or machine token it already
has: on a laptop, the person's own (for example `op` through the 1Password
app); on a server, that backend's machine token (`OP_SERVICE_ACCOUNT_TOKEN`,
`BWS_ACCESS_TOKEN`, a Keeper client config, a cloud service account). Each
manager still decides who can read what.

Members (interface version 1):

| Member | What it does |
|---|---|
| `references` | `op:app/api-key` for a reference backend, else `<config>#KEY`; reads the file, runs nothing |
| `launch` | wraps the command with `fnox exec` as above |
| `check` | fnox on PATH, the config, what Sane switches off, the keys, then `fnox check` |
| `resolve` | one `fnox get KEY` each; the value comes back on stdout only |
| `list` | names from the merged config files; no fnox call, no values |
| `store` | `fnox set KEY` with the value on stdin |
| `config_template(keys, settings)` | a starter `fnox.toml` listing each key with no values |

`retire` is left out: fnox's `remove` drops a key from the config, and its
docs don't say what it does at the backend, so Sane doesn't offer it.

`store` refuses a key with no backend (fnox would then write the value in
plain text), the `plain` provider, and a value with spaces or newlines at
either end (fnox trims what it reads from stdin, so the stored value would
differ). Read-only backends (1Password, Infisical, Doppler and others) can't
be written by fnox at all; set those values in the manager itself.

## Turn it on

1. Install fnox (https://fnox.jdx.dev/guide/installation.html) on every
   machine that runs the app.
2. Install the plugin into the app's `.sane/secrets` (git-ignored):

   ```bash
   python3 -m pip install --target .sane/secrets \
     "sane-secrets-fnox @ git+https://github.com/tortu-community/sane@<tag>#subdirectory=plugins/secrets-fnox"
   ```

3. Pin it in the app's `pyproject.toml`. The runner loads only a pinned
   plugin at that exact version:

   ```toml
   [tool.sane.secrets]
   fnox = "0.1.0"
   ```

4. In `.env`: `SECRETS_PROVIDER=fnox`.
5. Write `fnox.toml`. `config_template()` gives a starter from
   `.env.example`: each key with `if_missing = "error"` (or `"ignore"` when
   the key is optional), and its provider and reference filled in from a
   `# fnox: <provider>:<reference>` hint:

   ```
   API_KEY=   # fnox: op:app/api-key
   ```

6. `scripts/with-secrets.sh --check` until it says ready.

## Settings

In `.env` or the environment; the runner passes them to the provider and
never treats them as secrets.

| Setting | Default | Meaning |
|---|---|---|
| `FNOX_CONFIG` | the first of `fnox.toml`, `.fnox.toml`, `.config/fnox.toml` in the app root | the fnox config, relative to the app root or absolute |
| `FNOX_PROFILE` | none (fnox's top level) | fnox profile(s), comma-separated; fnox's own variable name, passed as `--profile` |

fnox also loads its global `config.toml` (`FNOX_CONFIG_DIR`, else
`~/.config/fnox`) under every project, and `check` reads it too.

Because Sane gives fnox the config by explicit path, fnox skips its directory
search, `fnox.local.toml` and (as far as its docs show) `fnox.<profile>.toml`.
Put profiles in `[profiles.<name>]` inside `fnox.toml`, or in a file it
imports; `check` flags a `fnox.<profile>.toml` it would miss.

## What Sane switches off, and why

Sane's line is "nothing on disk": a value lives in its manager and in the
running app's memory, nowhere else. Three fnox features cross it.

- **The daemon** (`[daemon] enabled = true`, off by default) holds resolved
  values in a background process between commands. Sane passes `--no-daemon`
  and `FNOX_DAEMON=off` on every call, and `check` reports a config that
  turns it on.
- **The sync cache** (`fnox sync`) writes an encrypted copy of each value
  into a secret's `sync` table, usually in `fnox.local.toml`, and fnox then
  reads that copy instead of the backend. fnox has no switch to ignore it.
  So Sane loads the config by explicit path (fnox then skips
  `fnox.local.toml`), `launch` refuses to run a key whose merged entry still
  has a `sync` table, and `check` also reports caches in `fnox.local.toml`.
- **`as_file`** makes fnox write a value to a temporary file and pass its
  path. `launch` refuses such a key; `check` reports it.

`check` also reports two ways a config can hold plain text: the `plain`
provider and a secret's `default`.

## Honest limits

- It adds a Rust binary to every machine that runs the app, and Sane trusts
  it with every value.
- fnox is young and mostly one maintainer. Sane doesn't control its fixes or
  its release pace; a breaking change in its flags or config would need a
  new version of this plugin.
- Values end up in the child's environment, like every Sane provider: any
  process that can read that environment can read them.
- `check` reads `fnox.toml` itself (imports, profiles and `inherits`
  included) to give exact messages; a config feature it doesn't model, such
  as a Lua plugin provider, is left to `fnox check`. `fnox check` resolves
  only keys with `if_missing = "error"`, so it can reach the backends;
  its output is never shown, since it is fnox's to keep value-free.
- fnox's lease backends and audit log are not changed by Sane. Leases add
  short-lived credentials, and the audit log names secrets, never values.
- Checked against fnox's own docs at 1.52.0; see Credits for the pages.

## Tests

```bash
uv sync --package sane-secrets-fnox
cd plugins/secrets-fnox
uv run --package sane-secrets-fnox pytest -q --cov=sane_secrets_fnox
```

Tests run against `tests/fake-bin/fnox`, a stand-in that records each call
and answers from a JSON file. No real fnox, backend or credential is used.
They pass the [conformance kit](../secrets-kit/) with and without a profile.

## Credits

- **[fnox](https://github.com/jdx/fnox)** by jdx (the author of mise), MIT
  licence ("Copyright (c) 2025 jdx", read from the LICENSE file shipped in
  the fnox 1.52.0 crate). This plugin calls the fnox binary and ships none of
  its code. Facts used here come from fnox's docs at
  https://fnox.jdx.dev (1.52.0): `cli/exec.html`, `cli/get.html`,
  `cli/set.html`, `cli/list.html`, `cli/check.html`, `cli/sync.html`,
  `cli/` (global flags), `reference/configuration.html`,
  `reference/environment.html`, `guide/daemon.html`, `guide/sync.html`,
  `guide/config-files.html` and `providers/overview.html`.
- **Borrowed:** the layout, stand-in CLI and tests of
  [secrets-sops](../secrets-sops/), and the [conformance kit](../secrets-kit/).
- **New:** one Sane provider that reaches every fnox backend while keeping
  Sane's "nothing on disk" line: daemon off, sync cache and `as_file`
  refused, plain text flagged, and a starter `fnox.toml` from `.env.example`.
