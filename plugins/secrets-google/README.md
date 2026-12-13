# secrets-google

**Package**: `sane-secrets-google` 0.1.0, entry point `google` (group `sane.secrets`)
**Licence**: Apache-2.0

A Sane secrets provider for Google Cloud Secret Manager. Each key in the app's
`.env.example` is one secret in a Google Cloud project. When a command starts,
the provider asks the gcloud CLI for the latest version of each secret, keeps
the values in memory and hands them to the command in its environment. No
value touches the disk or a command line.

It uses the gcloud CLI and the standard library only: no Google client
library, so the secrets runner can load it under any `python3`.

## Turn it on

1. Install it where the runner looks for plugins (`.sane/secrets` is
   git-ignored):

   ```sh
   python3 -m pip install --target .sane/secrets \
     "sane-secrets-google @ git+https://github.com/tortu-community/sane@<tag>#subdirectory=plugins/secrets-google"
   ```

2. Pin it in the app's `pyproject.toml`. Installed is not switched on: an
   unpinned or mismatched plugin stops the runner.

   ```toml
   [tool.sane.secrets]
   google = "0.1.0"
   ```

3. In `.env`, set the switch and the project:

   ```sh
   SECRETS_PROVIDER=google
   GSM_PROJECT=demo-prod-123456
   ```

4. Check it: `scripts/with-secrets.sh --check`. It prints problems only, never
   a value.

## Settings

| Setting | What it is |
| --- | --- |
| `GSM_PROJECT` | The project that holds the secrets. When empty, gcloud's own project is used: `CLOUDSDK_CORE_PROJECT`, or `gcloud config set project`. Set it, so a laptop that switched projects can't read another app's secrets. |
| `SECRETS_APP`, `APP_ENV` | The runner's own settings; they make up each secret's name. |

`GOOGLE_CLOUD_PROJECT` is not read: the Google client libraries use it, but
gcloud doesn't.

## Secret names

Each key maps to a secret named by the Sane standard,
`<SECRETS_APP>-<APP_ENV>-<key in lower case, _ as ->`. For an app called
`demo` in `prod`, `SECRET_KEY` is the secret `demo-prod-secret-key`. A hint in
`.env.example` names a different secret:

```sh
AUTH_GOOGLE_ID=     # gsm: shared-oauth-id
RESEND_API_KEY=     # optional
```

A key marked `# optional` is skipped when its secret can't be read. A
required one that can't be read stops the command, naming the secret and
whether it was missing or refused.

Secret IDs may hold letters, digits, `-` and `_`, up to 255 characters.

## Sign-in

The provider signs nobody in; gcloud uses whatever sign-in it already has.

- **Laptop**: `gcloud auth login`, with your own account.
- **Server**: the service account attached to the machine (Compute Engine,
  Cloud Run, GKE workload identity), or workload identity federation from
  another cloud. gcloud has to be installed there too; it finds an attached
  account by itself.
- **Never** a service account key file in the repo. If a key file can't be
  avoided, keep it outside the app folder and activate it with
  `gcloud auth activate-service-account`.

The account needs **Secret Manager Secret Accessor**
(`roles/secretmanager.secretAccessor`) on the secrets, or on the project, to
run the app. `store()` and `retire()` need more (Secret Version Manager to add
and disable versions; Admin to create a new secret). Listing needs Viewer.

## What it supports

| Member | What it does |
| --- | --- |
| `references` | Each key's version resource name, `projects/<p>/secrets/<name>/versions/latest`. Runs nothing. |
| `launch` | `gcloud secrets versions access latest --secret=<name>` for each key, values captured in memory. The command is returned unchanged. |
| `check` | gcloud on PATH; an active account (`gcloud auth list --filter=status:ACTIVE --format=value(account)`, which shows account names only) or `CLOUDSDK_AUTH_ACCESS_TOKEN_FILE`; a project; and each required secret readable. It reads each value and drops it, because reading is the only test that works with the Accessor role alone. |
| `resolve` | The values for a set of references, in memory. |
| `list` | This app's secrets (names starting `<app>-<env>-`) with their creation times, from `gcloud secrets list --format=json`. Never values. |
| `store` | Adds a new version with `gcloud secrets versions add <name> --data-file=-`; the value goes on stdin. Creates the secret first, with `--replication-policy=automatic`, if it doesn't exist. Takes a key (`API_KEY`, named by the standard) or a secret ID as is. |
| `retire` | After cutover, disables every enabled version but the newest (`gcloud secrets versions disable`). Never destroys or deletes; `gcloud secrets versions enable` turns a version back on. |

Every gcloud call runs with `CLOUDSDK_CORE_DISABLE_PROMPTS=1`, so it fails
rather than waiting on a prompt.

## Limits

- Values end up in the started command's environment, as with every Sane
  provider. Anything that can read that process's environment can read them.
- One gcloud call per key. Each starts a Python interpreter, so an app with
  many keys starts noticeably slower, and so does `--check`. Not measured
  yet.
- gcloud prints a secret as UTF-8 text, so binary secrets don't survive. Store
  text (base64 if needed).
- Regional secrets (`--location`) aren't supported yet.

## Credits

- [Google Cloud CLI](https://cloud.google.com/sdk): its LICENSE file says the
  CLI and its source are licensed under Apache-2.0. Read from the LICENSE of
  the installed release, 570.0.0.
- The [Secret Manager documentation](https://cloud.google.com/secret-manager/docs)
  and the gcloud reference pages for `secrets versions access`, `add`,
  `disable` and `list`, `secrets create` and `list`, `auth list`, and the
  properties guide.
- Layout, tests and the stand-in CLI follow `plugins/secrets-sops`; the naming
  standard comes from Sane's 1Password provider.

**New here**: a Secret Manager provider that needs only gcloud and the
standard library, a check that works with the least-privileged role, and
retirement that only ever disables.
