# Sane features

Everything an app gets from sane-core and the `sane` command, grouped by area.
For how each piece works, follow the links into [`core/docs/`](../core/docs/).

## Sign-in and accounts

- **Email and password** sign-in, with Argon2id hashes and common passwords refused.
- **Google, Microsoft, Authentik and magic-link** sign-in, through the built-in oauth-connect plugin.
- **Server-side sessions**, stored hashed; changing your password ends your other sessions.
- **Two-step sign-in** with an authenticator app, required for admins.
- **Sign-up gate:** open to anyone, limited to an allow list of emails or domains, or invite-only.
- **Rate limits** on sign-in, password change and the OAuth steps.
- **Profile pictures**, optional, re-encoded with their metadata stripped (HEIC included).
- **Export my data** as JSON and **delete my data**, for every signed-in user.

## Groups, roles and admin

- **Every row belongs to a group**, and every read goes through one scoped query.
- **Roles:** super admin, plus admin, member and viewer per group, and an app's own roles.
- **Plugins and apps add their own permissions** to Sane's roles.
- **Invites and join requests**, and a group switcher in the sidebar.
- **Admin pages** at `/admin`: users, members, invites, audit log, service keys and plugins.
- **Audit log:** an append-only record of who did what.
- **Service keys:** API keys for machines, stored hashed.

## Plugins

- **Plugin host:** plugins are found by entry point and load only when the app pins them.
- **Switches:** an admin turns a plugin off and on at `/admin/plugins` with no redeploy; off keeps its data.
- **Restart from settings**, for installs whose process manager restarts the server.
- **Sockets:** named, versioned extension points, so plugins can fill a slot sane-core defines.
- **Crash isolation:** a failing plugin is reported, not fatal.
- **`sane new-plugin`** scaffolds a plugin.
- **maps** (opt-in): map layers from GeoJSON or ArcGIS feeds.
- **costs** (opt-in): an app's monthly running costs through one read-only API.
- More plugins are written up as specs in [`plugins/`](../plugins/) and have no code yet.

## Connections

- **Encrypted credentials** for outside services, with key rotation.
- **Owned by a user, a group or the app**, with health tracking per connection.
- **Google access tokens** for connected accounts, refreshed and cached for you.

## Demo mode

- **One setting** (`DEMO=true`) turns a copy of an app into a public demo.
- **Fake data** seeded for you, reset every six hours, with a demo banner on every page.

## Data, jobs and email

- **Postgres everywhere**, in development and tests too, with Sane's tables in their own `sane` schema.
- **Separate migration tracks** for Sane, each app and each plugin.
- **UUIDv7 ids** that sort by creation time.
- **Background jobs and a scheduler** on Postgres (procrastinate).
- **Email sending** with per-language templates.
- **Backups** with restic, encrypted, with a restore test in CI.

## Screens

- **Next.js and React** console with shared components (`@tortu-ai/sane-ui`).
- **Light and dark themes** from design tokens.
- **WCAG 2.1 AA** checked with axe on the main screens, in both themes.
- **Translations:** English, Spanish and French ship in the box; an admin can reword any string without a release.

## Security

- **CSRF origin check**, security headers and a content security policy on every screen.
- **One HTML sanitizer** (nh3) for anything a user types.
- **Link checker** for user-typed links.
- **Structured logs** with request ids and secrets redacted; error reports to GlitchTip or Sentry, off by default.
- **OWASP ASVS 5.0 Level 1** checklist with evidence: [`core/docs/ASVS_L1.md`](../core/docs/ASVS_L1.md).

## CI for Sane and for apps

- **Every pull request:** gitleaks, Semgrep, pip-audit and pnpm audit.
- **Before a release:** Trivy scans of both Docker images; high or critical findings block it.
- **ZAP baseline scan** and **tenant-isolation tests**.
- **Licence check:** no GPL or AGPL dependency.
- **Reusable workflows** an app calls to get the same checks.

## The `sane` command

- **`sane init`** lays down a new app (backend, screens, deploy files, CI) and proves it boots.
- **`sane doctor`** checks an app's manifest, pin, plugins and dev server.
- **`sane upgrade`** checks a new sane-core version before you move to it.
- **`sane boot`**, **`sane set-hostname`** and **`sane new-plugin`** for onboarding, hostnames and plugins.
