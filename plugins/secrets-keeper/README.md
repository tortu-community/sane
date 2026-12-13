# secrets-keeper

**Package**: `sane-secrets-keeper` 0.1.0, entry point `keeper` (group `sane.secrets`)
**Licence**: Apache-2.0 (this package; the `ksm` CLI is MIT, below)

A read-only Sane secrets provider for [Keeper Secrets Manager](https://docs.keeper.io/keeperpam/secrets-manager/),
the server-side product beside the Keeper password manager. Every key
becomes a Keeper notation reference (`keeper://...`) in the environment, and
the app starts under `ksm exec`, which swaps each reference for its value
before the app starts. No value is put on a command line or written to disk
by Sane.

**Status: built, not live-tested.** It passes Sane's conformance kit against a
stand-in `ksm`, but nobody on the project has a Keeper Secrets Manager account
to test it against the real service. If you have one, run the live test and
open an issue with the results (they hold no values):

```bash
SANE_LIVE_KEEPER=1 SANE_LIVE_ONLY=keeper SANE_LIVE_KSM_FOLDER=<shared folder UID> \
  uv run scripts/live-secrets-providers.py
```

## Record names

The same standard as the 1password provider: the record titled
`<SECRETS_APP>-<APP_ENV>-<key, lower case, dashes>`, field `password`.
`SECRET_KEY` for an app called `demo`, in `prod`:

```
keeper://demo-prod-secret-key/field/password
```

A template hint names another record (by UID or title) and field:

```
STRIPE_KEY=   # keeper: XXXXXXXXXXXXXXXXXXXXXX/field/password
SMTP_USER=    # keeper: XXXXXXXXXXXXXXXXXXXXXX/field/login
SIGNING_KEY=  # keeper: XXXXXXXXXXXXXXXXXXXXXX            (field/password is added)
```

Titles in hints use Keeper notation's escaping (`\/`, `\[`, `\]`, `\\`); the
provider escapes the titles it makes itself. A key marked `# optional` is
only handed over when its record exists. Keys with hints need no
`SECRETS_APP` / `APP_ENV`.

## Turn it on

1. Install the CLI: `pip install keeper-secrets-manager-cli`
   (add `[keyring]` on a laptop to keep the config in the OS keyring).
2. Install the plugin into the app's git-ignored plugin folder:

   ```bash
   python3 -m pip install --target .sane/secrets \
     "sane-secrets-keeper @ git+https://github.com/tortu-community/sane#subdirectory=plugins/secrets-keeper"
   ```

3. Pin it in the app's `pyproject.toml`:

   ```toml
   [tool.sane.secrets]
   keeper = "0.1.0"
   ```

4. In `.env`: `SECRETS_PROVIDER=keeper` (plus `SECRETS_APP` and `APP_ENV`,
   which the template already has).
5. `scripts/with-secrets.sh --check`.

## Settings

The provider has no settings of its own beyond `SECRETS_APP` and `APP_ENV`.
Sign-in variables come from the calling environment only; `check()` flags
`KSM_CONFIG`, `KSM_CONFIG_BASE64_1` or `KSM_TOKEN` written in `.env`.

## Sign-in

Keeper Secrets Manager signs in as an *application* (a client device) made
once from a one-time access token, created in the Keeper vault and shared
with the folders the app needs.

- **Laptop**: `ksm profile init --token <one-time token>` once. With the
  keyring extra the config goes to the macOS Keychain, Windows Credential
  Manager or Linux Secret Service; without it, to a `keeper.ini` (0600).
- **Server**: make the config once, then set it base64-encoded as
  `KSM_CONFIG` in the service unit or CI secret store. `ksm` loads it without
  a profile.

`check()` flags a `keeper.ini` inside the app folder (it opens every record
shared with that application, and a `keeper.ini` in the working directory
wins over the others), one readable by other users, and a lone `KSM_TOKEN`
(a one-time token from which `ksm` would save a new `keeper.ini`).

## What it supports

| Member | | |
| --- | --- | --- |
| `references` | yes | The `keeper://` reference for each key. No subprocess. |
| `check` | yes | `ksm` on PATH, no sign-in material in `.env`, where the client config sits, and which required records are missing or have duplicate titles. |
| `launch` | yes | References in the environment, command wrapped in `ksm exec --`. Lists records first only when some keys are optional. |
| `resolve`, `list` | no | `launch` only wraps; nothing in this package handles values. |
| `store`, `retire` | **no** | Read only: `ksm secret update --field password=<value>` and `ksm secret add field` take values only as arguments, and `ksm secret add file` reads an edited template file, which would put the value on disk. Add and change records in the Keeper vault. |

`ksm secret list --json` prints UIDs, types and titles; it prints no field
values unless asked to (`-q ... -v`), which this provider never does.

## Honest limits

- **Values end up in the app's environment**, as with `op run`. Keeper says
  the same: use `ksm exec` only where the machine's other users and
  processes are trusted.
- Title references depend on titles being unique among the records shared
  with the application; `check()` flags duplicates. Pin a key to a UID with a
  hint when titles might clash.
- What `ksm exec` does with a reference it can't resolve wasn't confirmed;
  run `--check` after changing records.

## Credits

- [Keeper Secrets Manager CLI](https://pypi.org/project/keeper-secrets-manager-cli/)
  (`ksm`, source in [Keeper-Security/secrets-manager](https://github.com/Keeper-Security/secrets-manager)),
  **MIT** (from its PyPI licence metadata, OSI-approved MIT). This package
  only calls the installed CLI and contains none of Keeper's code.
- Record naming follows Sane's 1password provider
  (`scripts/secrets/providers/onepassword.py`). Layout, tests and stand-in
  CLI follow `plugins/secrets-sops`; checked with `plugins/secrets-kit`.

**New here:** the shared naming standard mapped onto Keeper notation, and
`check()` warnings about where the client config lives.
