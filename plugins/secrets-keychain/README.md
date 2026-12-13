# secrets-keychain

**Package**: `sane-secrets-keychain` 0.1.0, entry point `keychain` (group `sane.secrets`)
**Licence**: Apache-2.0

A Sane secrets provider for the keychain of the person signed in to the
laptop: macOS Keychain, Windows Credential Locker, or the Secret Service on
Linux (GNOME Keyring, KWallet). Each key in the app's `.env.example` is one
keychain entry. When a command starts, the provider reads each entry into
memory and hands the values to the command in its environment. It runs no
other program, so no value reaches a command line, and the OS keeps the
entries encrypted.

It talks to the keychain through the [keyring](https://github.com/jaraco/keyring)
library, the one Sane secrets provider with a dependency. keyring is imported
only when a method runs, so the runner can always load the plugin and say
plainly when keyring is missing.

**For laptops, not servers.** A server has no signed-in person with an
unlocked keychain; there, keyring finds no usable backend and `--check` says
so. Use an encrypted file (`sops`), Google Cloud Secret Manager (`google`) or
1Password with a service account on a server.

## Turn it on

1. Install it where the runner looks for plugins (`.sane/secrets` is
   git-ignored). pip installs keyring, and keyring's own dependencies for this
   OS, into the same folder:

   ```sh
   python3 -m pip install --target .sane/secrets \
     "sane-secrets-keychain @ git+https://github.com/tortu-community/sane@<tag>#subdirectory=plugins/secrets-keychain"
   ```

2. Pin it in the app's `pyproject.toml`. Installed is not switched on: an
   unpinned or mismatched plugin stops the runner.

   ```toml
   [tool.sane.secrets]
   keychain = "0.1.0"
   ```

3. In `.env`: `SECRETS_PROVIDER=keychain`.

4. Put each value in the keychain (below), then check:
   `scripts/with-secrets.sh --check`. It prints problems only, never a value.

## Settings

None of its own. `SECRETS_APP` and `APP_ENV`, the runner's own settings, name
the default service.

## Entry names

An entry is a service and an account. By default:

- service `sane/<SECRETS_APP>/<APP_ENV>`, so all of one app's keys in one
  environment sit together (`sane/demo/dev`);
- account: the key exactly as `.env.example` spells it (`SECRET_KEY`).

A hint names another entry. The text after the last `/` is the account;
anything before it is the service:

```sh
AUTH_GOOGLE_ID=   # keychain: shared/google-oauth-id   (service shared)
API_KEY=          # keychain: OTHER_NAME                (default service)
RESEND_API_KEY=   # optional
```

A key marked `# optional` is skipped when its entry is missing. A required one
that's missing stops the command, naming the entry.

To add a value by hand, use keyring's own command, which asks for the value
without echoing it:

```sh
.sane/secrets/bin/keyring set sane/demo/dev SECRET_KEY
```

(or `PYTHONPATH=.sane/secrets python3 -m keyring set sane/demo/dev SECRET_KEY`),
or the OS's own keychain app.

## Sign-in

None beyond the laptop's own: the keychain belongs to whoever is signed in.
macOS may ask once per entry whether Python may read it; choose Always Allow
for the Python that runs the app. On Linux the Secret Service collection has
to be unlocked (it usually unlocks with the desktop login).

## What it supports

| Member | What it does |
| --- | --- |
| `references` | Each key's entry as `keychain:<service>/<account>`. Reads nothing. |
| `launch` | `keyring.get_password` for each key, in memory. The command is returned unchanged. |
| `check` | keyring installed; a real OS keychain behind it (not keyring's `fail` or `null` backend, and not a `keyrings.alt` file backend, which would keep values in a file); and each required entry present. It reads each required value to test for it and drops it, as keyring has no "does it exist" call. |
| `resolve` | The values for a set of references, in memory. |
| `store` | `keyring.set_password`, in memory. Takes a key (default service) or `<service>/<account>`. Replaces the old value. |
| `list` | Not supported: keyring can't enumerate a keychain's entries. |
| `retire` | Not supported: an entry has one value and no versions. `store` already replaced the old value, so after cutover there's nothing left to retire, and deleting the entry would delete the value the app now uses. |

## Limits

- Laptop only (above).
- Values end up in the started command's environment, as with every Sane
  provider. Anything that can read that process's environment can read them.
- Anything running as the same user with the keychain unlocked can usually
  read the entries too; that's how OS keychains work.
- Entries live on one machine. A second laptop, or a teammate, needs them
  stored again; there's no sharing or history.
- Tested here against an in-memory keyring backend only; not yet run against
  a real macOS, Windows or Linux keychain.

## Credits

- [keyring](https://github.com/jaraco/keyring), first written by Kang Zhang
  and kept at jaraco/keyring: MIT. Read from the LICENSE file and the `License-Expression:
  MIT` metadata of keyring 25.7.0 as installed from PyPI. Its README is the
  source for the API, the supported backends, `set_keyring` and the `null`
  backend; the `fail` and `null` backends' behaviour was read from its source.
- Layout and tests follow `plugins/secrets-sops`; the per-app, per-environment
  naming follows Sane's 1Password provider.

**New here**: a keychain provider shaped to Sane's interface, with a check that
refuses keyring's fallback and plain-file backends so "nothing in plain text"
stays true.
