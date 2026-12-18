# Sane Data Model

> **Status: Normative for new tables.** This is the start of the data-model
> write-up. It sets the rules every table in sane-core and in apps built on
> Sane follows, then describes Sane's own tables as they change.

## Decisions (3 December 2026)

These were decided by the project owner on 3 December 2026. They narrow the
plan's "one data model for all nine apps": Sane's own tables are designed to
serve all nine apps, and each app's own tables are designed when that app's
tier comes.

1. **One database per app, with schemas inside it.** Each app's database
   holds Sane's tables in a `sane` Postgres schema and the app's own tables
   in a schema named after the app (`bugout`, `stax`). A plugin with tables
   (maps, costs) gets a schema of its own. Because they share one database,
   app tables link to Sane's users and groups with real foreign keys.
2. **Apps never change Sane's tables.** An app that needs more on a user or
   a group adds its own table keyed to that user or group.
3. **Separate migration histories.** Sane's migrations and each app's (and
   each plugin's) run as separate Alembic tracks, and an app declares the
   Sane version it needs.
4. **Postgres everywhere**, in development and tests too, through a local
   container. SQLite has no schemas, so it is not supported.
5. **UUIDv7 ids on every table.** They can't be guessed, they sort by time,
   and old app data imports without clashing.
6. **Every app row carries its group.** Group-owned rows have `tenant_id`
   (the group's id; a group is a `tenants` row), and one shared helper,
   `scope_to_tenant`, scopes every query by it so no screen can forget to.
   Postgres row-level security may be added later as a second lock.
7. **Each app has its own users.** There are no shared accounts across
   apps: the same person signs up to bugout and to stax separately. An
   outside sign-in provider (Keycloak, Authentik) is only an optional way to
   sign in to one install, never a shared user store.
8. **Live data moves by import script.** Each app gets a script that imports
   its live data into the new shape when its tier comes, tested on a copy
   first.
9. **One soft-delete rule, plus "delete my data" and export.** Every app
   table follows the same soft-delete rule, and Sane offers a "delete my
   data" action and an export that cover Sane's tables and each app's.
10. **Files live outside the database.** Photos, voice notes and other files
    sit in storage; tables keep only a reference to them.

### Where the code stands

The rules below already hold for Sane's tables except where this list says
otherwise. Each gap is closed by its own pull request. Decisions 1, 3 and 4
are built: Sane's tables are in the `sane` schema, apps and plugins run
their own Alembic tracks in their own schemas, an app's manifest names the
Sane version it needs, and Sane runs only on Postgres (see
[Schemas and migration tracks](#schemas-and-migration-tracks)).

- Two-step sign-in takes an authenticator app only; passkeys come later.
- `sane init` still copies Sane's first migrations into a new app's own
  Alembic history (ADR_S0001's snapshot); the app should run Sane's track
  from the installed package instead (`python -m sane_core.cli db upgrade`).
- Sane's `posts`, `tags`, `media`, `themes` and `registered_apps` have no
  `deleted_at` yet, so "delete my data" exports their rows but keeps them
  (each says so in the export).

## Table rules

Every new table, in sane-core or in an app, follows these rules. Older tables
that break one are listed under "Known exceptions" and are fixed only by a
migration of their own.

1. **Ids are UUIDs.** The primary key is `id`, a `String(36)` holding a UUID
   (`sane_core.database.UUIDMixin`, or `new_uuid()` as the default). New ids
   are UUIDv7 (decision 5); rows written before that keep their UUIDv4 ids,
   which stay valid. Ids are never sequential integers, so they don't leak counts and can be made
   before the row is written. A foreign key to an id is also `String(36)`.
2. **Times are time-zone aware, in UTC.** Every timestamp is
   `DateTime(timezone=True)` and is written as `datetime.now(UTC)`. Rows carry
   `created_at` and, when they change, `updated_at`
   (`sane_core.database.TimestampMixin`).
3. **JSON is JSONB on Postgres.** A JSON column uses
   `sane_core.database.JSONDocument`, which is `JSONB` on Postgres (Sane runs
   only on Postgres, tests included). Keep JSON for small, loosely shaped data (details,
   settings); anything you filter or join on gets a real column.
4. **App tables live in the app's own schema.** An app's tables sit in a
   Postgres schema named after the app, its `app_prefix` from
   `[tool.sane]` (`bugout.landmarks`, `stax.jobs`), and a plugin's in one
   named after the plugin. Table names carry no
   prefix. Sane's own tables are in the `sane` schema (`sane.users`,
   `sane.tenants`), so an app's tables never collide with Sane's or another
   app's. An app never creates a table in `sane` or `public`.
5. **Group-owned rows point at the group.** A row that belongs to a group
   has `tenant_id`, a real foreign key to `sane.tenants.id`, through
   `sane_core.tenancy.models.TenantScopedMixin`, and is read through
   `scope_to_tenant`.
6. **Names follow the naming convention.** Constraints and indexes are named
   by `sane_core.database.NAMING_CONVENTION` (`pk_<table>`,
   `fk_<table>_<column>_<referred table>`, `ix_<table>_<column>`, `uq_...`;
   no schema in the name), so Alembic
   diffs are stable across databases.
7. **Every schema change is an Alembic migration** with a working downgrade
   and a test. `alembic check` runs in CI (`test_models_match_migrations`), so
   the models and the migrations must agree.
8. **Secrets are never stored in the clear.** A token or key Sane checks is
   stored as a hash; a credential Sane has to use again is encrypted
   (`sane_core.connections.crypto`).
9. **One soft-delete rule.** A table whose rows people delete follows it:
   - it has `deleted_at`, a nullable time-zone-aware timestamp, through
     `sane_core.database.SoftDeleteMixin` (`row.soft_delete()`,
     `row.is_deleted`); a row is live while `deleted_at` is null;
   - deleting a row sets `deleted_at` and keeps the row, so whatever points
     at it stays attributable;
   - reads leave deleted rows out: `scope_to_tenant` does it for every
     group-owned table (pass `include_deleted=True` for the rare read that
     needs them), and `sane_core.database.exclude_deleted(stmt, Model)` does
     it for any other query;
   - only sign-in material and credentials that must stop working
     (sessions, tokens, a user's connections) are removed outright.

   Deleting a person or an account is this soft delete
   (`soft_delete_user`). Sane's other tables don't carry `deleted_at`:
   they never lose rows (`tenants`, `roles`, `audit_events`), record the end
   in a column of their own (a membership's `removed` status, an invite's
   `revoked_at`), or are listed under "Where the code stands".
10. **Rows that belong to a user are registered.** Every table, in Sane or
    in an app or plugin, whose rows belong to a user registers with the
    user-data registry (see "Export and delete my data" below), so the
    export and "delete my data" cover it.

### Known exceptions

- `themes.tokens` and `dev_audit_log.request_params` are plain `JSON` columns
  from before rule 3.
- `personas.persona_id` is an app-chosen `String(100)` key, not a UUID.
- `sane_config` is a single-row table keyed by the integer `1`.
- The job queue's tables (`procrastinate_jobs` and three more) are
  procrastinate's own design (integer ids, its own enum types). They sit in
  a `procrastinate` Postgres schema of their own, are created from
  procrastinate's schema SQL by migration `d24ca4ea7cc2`, and are never
  changed by hand. See `JOBS.md`.

## Schemas and migration tracks

Every Sane database holds one schema per owner, and each schema has its own
Alembic track: its own `versions/` folder and its own `alembic_version`
table inside that schema, so no history mixes with another.

| Schema | Holds | Track |
|---|---|---|
| `sane` | Sane's tables, `sane.alembic_version` | `sane_core/alembic/`, inside the installed package |
| `<app>` (`bugout`) | the app's tables, `bugout.alembic_version` | the app's `backend/alembic/` |
| `<plugin>` | a plugin's tables, if it has any | the plugin's own `alembic/` |

No plugin has tables yet (the maps plugin keeps its feed cache in memory).

`sane_core.database.Base` (the base for Sane's own models) puts every table
in `sane`. An app or plugin keeps its models on its own metadata and points
its `alembic/env.py` at `sane_core.migrations.run_track`:

```python
# models.py
from sqlalchemy.orm import DeclarativeBase
from sane_core.migrations import schema_metadata

class Base(DeclarativeBase):
    metadata = schema_metadata("bugout")

# alembic/env.py
from sane_core.migrations import run_track
from bugout.models import Base

run_track(schema="bugout", target_metadata=Base.metadata)
```

`run_track` creates the schema if it is missing, keeps the version table in
it, and limits autogenerate and `alembic check` to that schema, so a track
never sees, alters or drops Sane's tables or another app's. It refuses the
names `sane`, `public` and Postgres's own. It reads `DATABASE_URL` through
Sane's settings (pass `url=` to override) and works offline (`--sql`) too.

**Foreign keys to Sane.** An app table may point at `sane.users` and
`sane.tenants` with a real foreign key. Name the column itself, not a
string, because the app's metadata doesn't hold Sane's tables:
`ForeignKey(User.id, ondelete="CASCADE")`; on a mixin, build that column in
a `declared_attr`, since copying a mixin's column turns the key back into a
string. `TenantScopedMixin` already does this for `tenant_id`. Run Sane's track before the app's, so those tables
exist.

**Running the tracks.** Sane's migrations ship inside the `sane_core`
package (`sane_core/alembic/`, in the wheel too), so an app that installs
sane-core from a tag runs Sane's track without a checkout. One command runs
Sane's track to head, then the app's:

```bash
cd backend                              # the folder holding the app's alembic.ini
python -m sane_core.cli db upgrade      # or: --app-config path/to/alembic.ini
```

Without an app `alembic.ini` (given, or in the current folder) it runs only
Sane's track. A deploy script can call the same thing from Python:
`sane_core.migrations.upgrade_database("alembic.ini")`. Both read
`DATABASE_URL`. `sane_core.migrations.sane_config()` is an Alembic config
for Sane's track alone (`command.current(sane_config())`). Inside sane-core,
`alembic upgrade head` in `core/backend` still works: its `alembic.ini`
points at the package folder.

**Upgrading an older install.** The migration `68c07f783a8b` moves Sane's
tables from `public` into `sane` (`ALTER TABLE ... SET SCHEMA`, which keeps
rows, indexes and keys). Sane's track used to keep its version table in
`public`; on the next run it moves `public.alembic_version` into `sane` first,
but only when every revision in it is one of Sane's, so an app's own version
table in `public` is left alone. Downgrading past `68c07f783a8b` moves the
tables back to `public` and leaves the version table in `sane`; to go back
to an older sane-core after that, move it too
(`ALTER TABLE sane.alembic_version SET SCHEMA public`).

**The Sane version an app needs.** An app names it in its manifest, the
`[tool.sane]` table `sane init` writes into `backend/pyproject.toml`:

```toml
[tool.sane]
sane_core_version = "1.0.0"     # exactly this release; or a specifier such as ">=1.0,<2"
```

`create_sane_app` reads it before it builds anything (from
`SANE_PYPROJECT_PATH`, or the nearest `pyproject.toml` with a `[tool.sane]`
table above the working directory) and refuses to start with a
`SaneVersionError` naming both versions when the installed sane-core doesn't
match. A manifest without the key (sane-core's own) sets no requirement.

## Users (`users`)

| Column | Type | Notes |
|---|---|---|
| `id` | `String(36)` | UUID |
| `email` | `String(255)` | unique, stored lower-case |
| `hashed_password` | `String(255)`, null | Argon2id; null for OAuth and magic-link accounts |
| `email_verified_at` | timestamp, null | when a provider or magic link proved the email |
| `is_sane_admin` | bool | Sane super admin |
| `display_name` | `String(200)`, null | shown in the UI; null means show the username |
| `username` | `String(150)` | every account has one, unique ignoring case (`uq_users_username_lower` on `lower(username)`); see "Username" below |
| `username_provisional` | bool | true while `username` is a provisional name Sane made (`user-` and 8 random hex digits) |
| `preferred_language` | `String(35)`, null | BCP-47 tag; null means no preference |
| `picture_id`, `picture_small_id` | `String(32)`, null | media-store ids of the profile picture (512 and 128 px WebP); null means no picture |
| `deleted_at` | timestamp, null | soft delete |
| `created_at`, `updated_at` | timestamp | |

**Preferred language.** A BCP-47 tag (`en`, `es-MX`, `fr-CA`) whose language
is one Sane ships UI strings for: `en`, `es`, `fr`
(`sane_core.i18n.languages.SUPPORTED_LANGUAGES`, also importable from
`sane_core.users.languages`). It is stored in canonical case (`es-MX`).
Anything else is refused with a 422. It picks the language of the screens and
of the API's error messages for that user, ahead of the browser's
`Accept-Language`; see `docs/TRANSLATIONS.md`.

**What Sane calls a person.** The display name; without one, the
username. Every account has a username, so the email never shows through a
label (the helper keeps an email fallback only as a safety net).
`sane_core.users.user_label(user)` holds that rule (`userLabel` in the
console's `lib/users/label.ts`), and everything that names someone uses it:
the sidebar, the dashboard greeting, the admin user list, the members and
join-request lists (their `name` field), the audit log's `actor_name`, the
dev tools' `developer_tools_enabled_by_name`, the invite email's "who invited
you", and the hub's SSO token (`preferred_username`, once the name is chosen;
never a provisional one). The email stays the account's sign-in key: sign-in,
invites and account linking go by it, and it is still shown on the person's
own account page and to admins managing accounts.

**Username.** Required on every account and unique ignoring case, because it
names people in labels and in other apps' records (Docket and Bastion record
who answered by username). The rules are in
`sane_core.auth.username_rules`; changes go through `sane_core.auth.usernames`
and are audited as `user.username.update` (`{"source": ...}`, never the
names). How each account gets one:

* **Authentik sign-in:** its `preferred_username`, kept when it is a string
  of 1 to 150 characters after NFC normalization and trimming, with no
  control, format (bidi overrides, zero-width), private-use, unassigned or
  line-separator characters (`clean_username`). Authentik owns it: each
  sign-in there refreshes it, the person can't change it in Sane, and a
  missing or unusable claim keeps the stored name. A name another account
  already has (ignoring case) doesn't fail the sign-in: the account keeps its
  current name (a new account gets a provisional one), and
  `user.username.conflict` is audited and a warning logged, both without the
  names.
* **Password sign-up:** required in the form and in `POST
  /api/v1/auth/register`: 3 to 150 letters, digits, `.`, `_` or `-`, not the
  shape of a provisional name (`check_chosen_username`); a bad one is a 422
  `invalid_username`, a taken one a 409 `username_taken`, checked before the
  email so the answer says nothing about which emails have accounts.
* **Google, Microsoft, magic link, invites, accounts an app or script
  makes** (`create_user` without `username`, or a bare `User()`): a
  provisional name, `user-` and 8 random hex digits, never taken from the
  email, with `username_provisional` true. Microsoft's `preferred_username` is
  usually an email or UPN and Google sends none, so neither is used. An
  invite is accepted by an account that signed in one of these ways, so it
  gets its name the same way.
* **Choosing one:** while the name is provisional and Authentik doesn't own
  it (`username_editable` on `/api/v1/auth/me`), the console shows only a
  "Choose a username" step after sign-in, and `PATCH /api/v1/auth/me` takes
  `username` once (same rules as sign-up). After that it is fixed in the
  screens; `PATCH` answers 409 `username_not_editable`.
* **The CLI:** `python -m sane_core.cli users set-username EMAIL USERNAME`
  sets any account's name (same rules) and clears the flag; for an Authentik
  account it warns that the next sign-in there sets Authentik's name again.
* **Existing accounts** (migration `8589dd14ab21`): each gets a provisional
  name and the flag. Authentik accounts get their real name at their next
  sign-in there; everyone else is asked to choose one at theirs.

"Delete my data" replaces the username with a fresh provisional one (the old
name is free again); the export includes the name and the flag.

**Soft delete.** `sane_core.users.service.soft_delete_user` sets
`deleted_at`, ends the user's sessions and revokes open invites to their
email. After that:

- no sign-in method opens a session for them: `create_session` and
  `get_or_create_user_by_verified_email` raise `AccountDeletedError`
  (`account_deleted`, 403), and password login answers its usual neutral 401;
  an OAuth callback or a magic link sends them to
  `/login?notice=account_deleted` instead;
- a leftover session token no longer authenticates;
- they can't be invited to a group (`account_deleted`);
- their row and every row pointing at it (memberships, connections, content)
  are kept, and their email stays taken.

**Profile picture.** Optional; without one the screens show the user's
initials (`Avatar` in `@tortu-ai/sane-ui`). The bytes live in the media store
(`MEDIA_STORE_*`, `sane_core.storage.get_media_store`), never in the
database; the row holds only the two storage ids. `POST /api/v1/auth/me/picture`
takes a multipart upload (part `file`, at most 10 MB and 50 megapixels),
decodes it with Pillow whatever its name or type says, applies the EXIF
orientation, crops it square and stores two WebP files written from the
pixels alone: no EXIF, GPS, XMP, ICC or comment survives, and the uploaded
file is never kept. `GET` serves it (`?size=small` for 128 px) to its owner
only, with `nosniff` and a `v` in the URL that changes with the picture;
`DELETE` removes it. A Sane admin sees and removes anyone's under
`/api/v1/admin/users/{id}/picture`. Old files are deleted once the change
commits, and a new picture's files once its transaction rolls back. `/me`
answers `picture_url` and `picture_small_url` (null without a picture).
HEIC needs the `heic` extra (`sane-core[heic]`), which Sane's Docker image
has on, built from source to decode only; see
`docs/adr/ADR_S0020_Profile_Pictures_Pillow_And_Pillow_Heif.md`. A soft
delete keeps the picture, like the rest of the row.

The user reads and changes their own profile through `GET` and `PATCH`
`/api/v1/auth/me` (`display_name`, `preferred_language`, and `username` once
while it is provisional; `GET` also answers `username_provisional`,
`username_editable` and `username_owned_by_provider`), downloads their
data from `GET /api/v1/auth/me/export` and deletes it, with the account,
through `POST /api/v1/auth/me/delete` (see "Export and delete my data").

## Export and delete my data

Sane doesn't know an app's tables, so every module whose rows belong to a
user registers a *source* with the user-data registry
(`sane_core.users.data`): a key, an exporter that returns that user's rows
and an eraser that removes them. Sane registers its own tables the same way.

**Registering an app's or plugin's tables.** Once, at startup:

```python
from sane_core.users import register_user_data, register_user_table

# A table keyed on a user id that follows the soft-delete rule: exported,
# and soft-deleted when its user deletes their data.
register_user_table(Landmark, owner="bugout", user_column="user_id")

# Rows removed outright instead (nothing points at them):
register_user_table(PushToken, owner="bugout", erase="delete", exclude=("token",))

# Anything else: the two functions, async (db, user).
register_user_data("bugout.alerts", owner="bugout", export=export_alerts, erase=erase_alerts)
```

- The key is `<owner>.<name>`; `register_user_table` takes the name from
  the table, without the app's prefix (`bugout_landmarks` is
  `bugout.landmarks`). Registering the same source twice is a no-op; a
  different source under a taken key is refused.
- `register_user_table` refuses a table without `deleted_at` unless you say
  `erase="delete"`, or `erase=None` with a `kept_reason` (the rows are
  exported but kept). `exclude` names columns never exported.
- An exporter returns a list of dicts; an eraser returns how many rows it
  removed or soft-deleted. Erasers run in one transaction: if one fails,
  nothing is deleted.

**The export** (`GET /api/v1/auth/me/export`, `RATE_LIMIT_ACCOUNT_EXPORT`)
is a JSON download: `format` (`sane.user_data_export`), `version`,
`exported_at`, `user_id`, `never_exported`, and `sources`, where each
source has its `rows`, the fields it `left_out`, and, when its rows survive
"delete my data", `kept_on_delete` with the reason. It includes the user's
soft-deleted rows, since they are still kept. It never holds password
hashes, session or sign-in tokens, connection credentials or API key
hashes: each source leaves out its secret columns by name, and as a
backstop any field whose name looks like a secret (`password`, `token`,
`hash`, `credential`, `secret`, `*_key`) is dropped and listed under
`left_out`. Records `user.data.export`.

**Delete my data** (`POST /api/v1/auth/me/delete`,
`RATE_LIMIT_ACCOUNT_DELETE`) takes `{"confirm": "<the account's email>"}`
(any case; anything else is a 422 `confirmation_mismatch` and nothing
changes). It runs every eraser, then `soft_delete_user` (every session
ends, open invites are revoked), clears the session cookie, and records
`user.data.delete` with the rows erased per source and the sources kept.

Sane's own sources:

| Source | Rows | On "delete my data" |
|---|---|---|
| `sane.account` | the `users` row, without `hashed_password` | display name, language and password cleared; the row is soft-deleted and the email stays taken |
| `sane.profile_picture` | the stored 512 px picture, base64 WebP | removed, with its files |
| `sane.sessions` | sessions, without `token_hash` | ended by the account delete |
| `sane.sign_in_identities` | `external_identities` | kept, so the deleted account can't be signed in to again |
| `sane.group_memberships` | `memberships` | kept: groups keep their member history |
| `sane.connections` | the user's connections, without `encrypted_credentials` | deleted (each records `connection.delete`) |
| `sane.posts`, `sane.tags`, `sane.media`, `sane.themes`, `sane.registered_apps` | rows they own | kept for now (no `deleted_at` yet) |

The audit log isn't exported or erased: it is Sane's record and names
users only by id.

## Two-step sign-in (`totp_authenticators`, `two_step_recovery_codes`)

A user may turn on two-step sign-in with an authenticator app
(`sane_core.auth.two_step`, TOTP through pyotp). Admins must
(see [SECURITY.md](./SECURITY.md)).

`totp_authenticators`, one row per user:

| Column | Type | Notes |
|---|---|---|
| `id` | `String(36)` | UUIDv7 |
| `user_id` | FK `users.id`, unique | cascade on delete |
| `encrypted_secret` | text | Fernet ciphertext of the base32 secret, made with the connections keys |
| `key_version` | int | which configured key encrypted it (rotation as for connections) |
| `confirmed_at` | timestamp, null | null while enrolling: two-step is on once a first code confirms it |
| `last_used_step` | bigint, null | the 30-second step of the last accepted code; a code at or before it is refused (no replay) |
| `created_at`, `updated_at` | timestamp | |

`two_step_recovery_codes`, ten per user while two-step is on:

| Column | Type | Notes |
|---|---|---|
| `id` | `String(36)` | UUIDv7 |
| `user_id` | FK `users.id`, indexed | cascade on delete |
| `code_hash` | `String(64)`, unique | SHA-256 of the normalized code; the code itself is shown once and never stored |
| `used_at` | timestamp, null | each code works once |
| `created_at` | timestamp | |

A recovery code has 80 bits of randomness, so a fast hash is enough (as for
service keys). Making new codes deletes the old ones; turning two-step off
deletes the authenticator and every code.

**Pending sessions (`sessions.two_step_pending`).** For a user with two-step
on, every sign-in method makes its session with `two_step_pending` true, for
`TWO_STEP_PENDING_MINUTES`. Such a session signs nobody in: only
`POST /api/v1/auth/two-step/verify` reads it. A right code clears the flag,
gives the session a new token and its full lifetime.

## Connections (`connections`)

A connection is a stored credential for an outside service (a GitHub token,
an LLM key, a Google OAuth grant, an SMTP server). It belongs to a user, a group
or the app.

| Column | Type | Notes |
|---|---|---|
| `owner_kind` | `String(16)` | `user`, `group` or `app` |
| `owner_id` | `String(100)` | a `users.id`, a `tenants.id`, or the app's id (`bugout`) |
| `provider_type`, `name` | | unique per owner |
| `encrypted_credentials` | text | Fernet ciphertext of a JSON document |
| `key_version` | int | which configured key encrypted it |
| `scope`, `health_status`, `last_used_at` | | |

`owner_id` points at a different table for each kind, so it has no foreign
key; `create_connection` checks a user or group owner exists. Service
functions take `owner=` as a `User` (that user) or a
`sane_core.connections.service.ConnectionOwner` (`.user(id)`, `.group(id)`,
`.app(id)`).

**Keys and rotation.** `CONNECTIONS_MASTER_KEY` is key version 1.
`CONNECTIONS_KEYS` adds more as `'<version>:<key>'` pairs
(`2:<key>,3:<key>`). The highest version encrypts new secrets, and each
secret is decrypted with the version it records. To rotate:

1. add a key with a higher version to `CONNECTIONS_KEYS` and restart;
2. run `python -m sane_core.cli connections rotate-keys`, which re-encrypts
   every older secret with the new key and lists any it couldn't read;
3. remove an old key only once no row uses its version.

Sane refuses to start with no key at all (outside `ENV=test`), and a startup
error never prints a key.

**Google access tokens.** A `google-oauth` connection keeps the refresh
token and the client that minted it, never an access token. Code calling a
Google API on the owner's behalf asks
`sane_core.connections.google.google_access_token(db, connection=...)`,
which runs the refresh grant at Google's token endpoint and keeps the access
token in the process's memory until a minute before it expires (one refresh
at a time per connection; reconnecting or deleting drops it). A refresh sets
`health_status`: `ok` when it works, `failed` with
`GoogleReconnectNeededError` (409 `connection_reconnect_needed`) when Google
refuses the refresh token, `degraded` with `GoogleTokenUnavailableError`
(503 `connection_unavailable`) when Google can't be reached. The access token
never goes over Sane's API. The Connections page's Test button runs the same
refresh for a Google connection.

## Email (`sane_core.email`, no table)

An app sends email with `send_email`, through an email connection:

```python
from sane_core.email import send_email

await send_email(db, to=user, template="notification",
                 context={"title": "Fire nearby", "message": "..."})
```

| Connection type | Credentials |
|---|---|
| `smtp` | `host`, `port` (587), `username`, `password`, `from_address`, `security`: `starttls` (default) or `tls` |
| `resend` | `api_key`, `from_address` |

`from_address` is `a@example.com` or `Name <a@example.com>`.

- **Which connection.** The app's (`owner_kind='app'`, `owner_id` =
  `APP_ID`, or the `app_id` argument), or the group's when `group_id` is
  given. There is no fallback from a group to the app. When the owner has
  several email connections, `connection_name` picks one. None is
  `email_connection_missing` (503); several and no name is
  `email_connection_ambiguous` (409).
- **Health.** Each send sets the connection's `last_used_at` and
  `health_status` (`ok`, or `failed` when the send fails) and flushes; the
  caller commits. A failed send raises `email_send_failed` (502), whose
  message names the connection id and the exception type only, never the
  secret.
- **Templates.** `<dir>/<name>/<language>/subject.txt`, `body.txt` and
  `body.html`, rendered with the standard library's `string.Template`
  (`$name`; Jinja2 is not a sane-core dependency). Values are HTML-escaped
  in `body.html`; the subject is folded onto one line. Lines starting `##`
  are comments. An app passes its own folders as `template_dirs`; they are
  searched before Sane's. Sane ships `notification` (`title`, `message`) in
  `en`, `es` and `fr`; the Spanish and French are machine translations
  awaiting review.
- **Language.** The `language` argument, else the recipient user's
  `preferred_language`, else English; `es-MX` tries `es-MX`, then `es`, then
  `en`.
- **Console.** `EMAIL_BACKEND=console` needs no connection and sends
  nothing: it logs each message and keeps the last 100 in
  `sane_core.email.console_outbox()`. Refused in production.

Sign-in mail (magic links, group invites) still goes through
`sane_core.auth.email` and the `MAGIC_LINK_PROVIDER` settings.

## Service keys (`service_keys`)

API keys for Helm, app-to-app calls and devices
(`sane_core.service_keys`). A key looks like `sane_<prefix>_<secret>` and is
shown once, when it is issued.

| Column | Type | Notes |
|---|---|---|
| `name` | `String(200)` | what it is for |
| `owner_kind`, `owner_id` | | `app` (the app's id; works in any group) or `group` (a `tenants.id`; works only there) |
| `prefix` | `String(16)` | 12 hex characters from the key, unique; shown in lists |
| `key_hash` | `String(64)` | SHA-256 of the whole key, unique; the key itself is never stored |
| `permissions` | JSONB | registered permission keys from `sane_core.access` |
| `expires_at`, `revoked_at`, `last_used_at` | timestamp, null | |
| `created_by_id` | FK `users.id`, null | |

A key has 256 bits of randomness, so a fast hash is enough. A route takes a
key with the `require_service_permission("<permission>")` dependency, which
reads `Authorization: Bearer sane_...`, answers 401 (`service_key_invalid`)
for a missing, unknown, revoked or expired key and 403 when the key lacks the
permission. An app key may name the group it works in with the
`X-Sane-Group` header (any group that exists; one that doesn't is a 403); a
group's key works only in its own group, and naming another is a 403. The
header never picks a group for a signed-in session: behind the tenancy
firewall, a session request that names a group other than the one it is
working in is refused with `group_forbidden` (403).

## Audit log (`audit_events`)

An append-only record of changes (`sane_core.audit`). Write a row with
`record_audit(db, action=..., actor=..., ...)` from the service function
that makes the change, in the same transaction.

| Column | Type | Notes |
|---|---|---|
| `occurred_at` | timestamp | |
| `actor_kind`, `actor_id` | | who did it: `user`, `service_key` or `system` |
| `acting_as_kind`, `acting_as_id` | null | whom they acted as (a key's app or group; an admin's persona) |
| `tenant_id` | null | the group it happened in |
| `action` | `String(100)` | `<thing>.<verb>`: `user.delete`, `connection.create` |
| `target_kind`, `target_id` | null | what it was done to |
| `request_id` | null | from `sane_core.audit.request_id_var` when something sets it |
| `details` | JSONB, null | small context, never secrets |

The ids are plain strings, not foreign keys (an exception to rule 5), so the
history outlives the users, groups and keys it names. The ORM refuses to
update or delete a row. `record_audit` drops any `details` key whose name
looks like a secret and refuses details over 2000 characters.

Sane records these today: `user.profile.update`, `user.username.update`,
`user.username.conflict` (Authentik sent a name another account has),
`user.delete`,
`user.data.export`, `user.data.delete`, `user.password.change` (with how
many other sessions it ended), `user.password.change_fail` (a wrong current
password),
`connection.create`, `connection.update`, `connection.delete`,
`connections.rotate_keys`, `service_key.issue`, `service_key.revoke`,
`membership.request`, `membership.approve`, `membership.decline`,
`demo.seed`, `demo.wipe`, `translation_override.set`,
`translation_override.delete`, `two_step.enable`, `two_step.disable`,
`two_step.recovery_codes.regenerate`, `two_step.recovery_code.use`,
`two_step.sign_in.fail`.

## Demo marks (`demo_marks`)

Which users and groups are demo data (`sane_core.demo`, see `DEMO.md`). The
demo seed marks each user and group it makes; the demo reset deletes exactly
the marked ones, plus groups only demo users belong to, and what hangs off
them. Nothing else in the database is touched.

| Column | Type | Notes |
|---|---|---|
| `kind` | `String(16)` | `user` or `group` |
| `target_id` | `String(36)` | a `users.id` or a `tenants.id`; unique with `kind` |
| `created_at` | timestamp | |

`target_id` points at a different table for each kind, so it has no foreign
key (like `connections.owner_id`). Demo users are deleted outright on a
reset, not soft-deleted (an exception to rule 9), so their `@example.com`
addresses are free for the next seed; their audit rows stay. The reset
writes `demo.wipe` and the seed `demo.seed` to the audit log.

## Plugin switches (`plugin_switches`)

Which plugins an admin switched on or off at `/admin/plugins`
(`sane_core.plugins.switches`; see `PLUGIN_DEV.md`, "Switching plugins on and
off"). One row per plugin someone switched; a plugin with no row is on.
Install-wide, not per group, and switching never deletes a plugin's data.

| Column | Type | Notes |
|---|---|---|
| `plugin_id` | `String(64)` | primary key; the plugin's id (its entry-point name) |
| `is_on` | `Boolean` | |
| `changed_at` | timestamp | the last change |
| `changed_by` | `String(36)`, null | FK `users.id`, `SET NULL` when the user goes |

Rows stay when a plugin is switched back on, so the last change stays
visible. Each change writes `plugin.switched_on` or `plugin.switched_off` to
the audit log; a restart from the admin pages writes `sane.restart_requested`.

## Admin pages and API (no new table)

Read and manage routes over the tables above (`sane_core.admin`), and the
screens under `/admin` in `core/frontend` that use them. Two group
permissions guard the group pages: `audit.view` and `service_keys.manage`.
The `admin` role has both; `member` and `viewer` have neither. A Sane admin
passes every check, as before.

Every list is paged on the server: `limit` (1 to 100, default 25) and
`offset`, answered as `{items, total, limit, offset}`.

| Route | Who | What |
|---|---|---|
| `GET /api/v1/admin/access` | any signed-in user | whether they are a Sane admin, the active group, the permissions they hold there, and the registered permissions and roles; the screens use it to show only the pages a user may open |
| `GET /api/v1/admin/users` | Sane admin | search (`q`, email or name), `status` (`active`, `deleted`, `all`), `sort` and `order` |
| `GET /api/v1/admin/users/{id}` | Sane admin | one user and every group they belong to or asked to join |
| `DELETE /api/v1/admin/users/{id}` | Sane admin | `soft_delete_user`, audited as `user.delete`; refuses the caller's own account (409 `cannot_delete_self`) |
| `GET /api/v1/admin/audit` | Sane admin | every row, newest first; filters `group_id`, `action`, `actor`, `since`, `until` |
| `GET /api/v1/admin/service-keys` | Sane admin | app keys |
| `POST /api/v1/admin/service-keys` `{name, app_id, permissions, expires_at?}` | Sane admin | issues an app key; the answer holds the whole key once |
| `POST /api/v1/admin/service-keys/{id}/revoke` | Sane admin | revokes an app key |
| `GET /api/v1/groups/{id}/audit` | `audit.view` in that group | the group's rows only (`tenant_id` is the group), same filters |
| `GET /api/v1/groups/{id}/service-keys` | `service_keys.manage` in that group | the group's keys only |
| `POST /api/v1/groups/{id}/service-keys` `{name, permissions, expires_at?}` | `service_keys.manage` in that group | issues a group key; each permission must be one the caller holds in the group |
| `POST /api/v1/groups/{id}/service-keys/{key_id}/revoke` | `service_keys.manage` in that group | revokes one of the group's keys; another group's key answers 404 |

Others get 403 (`admin_required` or `not_allowed`), and an admin without
two-step sign-in gets 403 `two_step_setup_required` (`audit.view` and
`service_keys.manage` are admin-only permissions); someone outside the group
gets 404 `group_not_found`, as with the other group routes. The audit
`action` filter matches exactly, or as a prefix when it ends with a dot
(`membership.`); `actor` matches a user's id or email; `since` counts and
`until` doesn't. Issuing and revoking a key go through `issue_service_key`
and `revoke_service_key`, so both are audited (`service_key.issue`,
`service_key.revoke`). Members, invites and join requests keep their
existing routes below.

The screens: `/admin` lists the pages the user may open, and Settings links
to the same list under Administration. Users is for Sane admins; Members,
Audit log and Service keys follow the permissions above in the active group
(a Sane admin also sees every audit row and the app keys). Plugins is for
Sane admins. Users, Members
and Audit log have a Print button and a print stylesheet that drops the
shell and the paging controls and prints the rows on screen. The pages'
text is plain English kept at the top of each page file for now; it moves
to the translation catalog later.

## Sign-up gate (no table)

Who may get an account at all (`sane_core.auth.signup`), set by
configuration:

| Setting | Values |
|---|---|
| `SIGNUP_MODE` | `open` (default), `allowlist`, `invite_only` |
| `SIGNUP_ALLOWED_EMAILS` | comma-separated addresses, for `allowlist` |
| `SIGNUP_ALLOWED_DOMAINS` | comma-separated domains, for `allowlist`; exact match (`example.com` doesn't cover `mail.example.com`) |

`allowlist` with both lists empty is a startup error (that is
`invite_only`). The gate runs only where an account is **created**: password
register, and `get_or_create_user_by_verified_email` (magic link, Google,
Microsoft) just before it makes a new user. Signing in to an account that
already exists is never gated, so closing sign-ups locks nobody out; delete
an account to remove someone.

| Mode | Who gets an account |
|---|---|
| `open` | anyone |
| `allowlist` | a **proved** email on the list, or someone holding an invite |
| `invite_only` | someone holding an invite |

- **Proved email:** a magic link, Google (`email_verified`), a Microsoft
  personal account, or a Microsoft token with `xms_edov`. A Microsoft work or
  school email without `xms_edov` is set by that tenant's admin and proves
  nothing (`email_verified=False` on `get_or_create_user_by_verified_email`).
- **Holding an invite:** with a proved email, any open invite (not accepted,
  revoked or expired) to that address. A password sign-up proves nothing
  about its email, so in a closed mode it must send that invite's token as
  `invite_token` on `POST /api/v1/auth/register`; the list alone never admits
  a password sign-up.
- **Refusals** are one error, `signup_not_allowed` (403, "Sign-ups are closed
  here."), whatever the reason. In a closed mode password register checks the
  gate before it checks for a taken email, so it doesn't say which emails
  have accounts. The OAuth callback sends a refused sign-up to
  `/login?notice=signup_closed`.

Apps that create users themselves call
`check_signup_allowed(db, email=..., email_verified=..., invite_token=...)`
first, or go through `get_or_create_user_by_verified_email`.

## Join requests (`memberships`, no new table)

A signed-in user can ask to join a group by its handle; a group admin
approves or declines. A request is a `memberships` row with
`status='pending'` and role `member`, so it uses the same one-row-per-person
rule and the same permission checks as everything else. Only `approved`
grants access.

| Route | Who | Does |
|---|---|---|
| `POST /api/v1/groups/join-requests` `{slug}` | any signed-in user | asks; 201 with `status: pending`. Asking again while pending returns it unchanged; a member gets `already_member` (409); an unknown handle `group_not_found` (404) |
| `GET /api/v1/groups/{id}/join-requests` | `members.manage` | pending requests, oldest first (`user_id`, `email`, `requested_at`) |
| `POST /api/v1/groups/{id}/join-requests/{user_id}/approve` `{role?}` | `members.manage` | `pending` → `approved` with `role` (default `member`); only a group admin can let someone in as `admin` |
| `POST /api/v1/groups/{id}/join-requests/{user_id}/decline` | `members.manage` | `pending` → `removed` |

Approving or declining anything but a pending request is
`join_request_not_found` (404); approving a deleted account is
`account_deleted`. Someone declined or removed may ask again (the row goes
back to `pending`). Each request, approval and decline writes an audit row
(`membership.request`, `membership.approve` with the role,
`membership.decline`). Service functions: `request_to_join`,
`list_join_requests`, `approve_join_request`, `decline_join_request` in
`sane_core.tenancy.groups`.

## Active group and the switcher (`sessions.active_tenant_id`)

Each sign-in session remembers one active group. `GET /api/v1/groups` lists
the caller's approved groups with `active_group_id`; `PUT
/api/v1/groups/active` `{group_id}` switches it (`null` clears it) and
refuses a group the caller isn't an approved member of (`not_a_member`,
404). A group id that doesn't exist gets the same answer, so the route can't
be used to find out which ids exist; only a Sane super admin, who may pick
any group, is told `group_not_found`.

The console shows this as the group switcher in the sidebar
(`components/shell/Group_Switcher.tsx`): a labelled select of the user's
groups plus "No group selected". Choosing one calls `PUT /groups/active` and
refreshes the route, so pages read the new group. It shows nothing for
someone in no group. An app's own frontend can reuse `lib/api/groups.ts`
(`listMyGroups`, `setActiveGroup`) or the `GroupSwitcherView` component.

## Translation overrides (`translation_overrides`)

A wording fix an admin saves without a release (`sane_core.i18n`). One row
makes one string read differently in one language, and wins over the string
files of Sane and of every app, in the screens and in API error messages.
Deleting the row brings the file's text back.

| Column | Type | Notes |
|---|---|---|
| `language` | `String(35)` | a shipped language: `en`, `es` or `fr` |
| `key` | `String(200)` | the string's dotted key (`sane.login.title`), indexed |
| `text` | text | what it should say; for a key the server's files know, only the placeholders the English text has |
| `updated_by_id` | FK `users.id`, null | the admin who last saved it |
| `created_at`, `updated_at` | timestamp | |

One row per (`language`, `key`) (`uq_translation_overrides_language`). Only a
Sane super admin reads or changes them, through `/api/v1/i18n/overrides`; each
worker reloads them every `I18N_OVERRIDES_REFRESH_SECONDS` (60 by default).
