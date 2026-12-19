# Security — Baseline and Threat Model

> This document establishes the security baseline for Sane. Every change that touches auth, credentials, session management or the public API gets a security review before it merges.

How Sane's code measures up against OWASP ASVS 5.0 Level 1, requirement by requirement, with evidence and gaps: [`ASVS_L1.md`](./ASVS_L1.md).

---

## Security Baseline

| Control | Implementation | Phase |
|---|---|---|
| Password storage | Argon2id via `pwdlib` (`sane_core/auth/service.py`), never plaintext. Hashes from before the passlib to pwdlib swap (bcrypt, cost 12) still verify and are rehashed to Argon2id at the next successful sign-in (`verify_and_upgrade_password`) | 1 |
| Password rules | One module, `sane_core/auth/passwords.py`, used wherever a password is set (sign-up and the password change; Sane has no password reset). 8 to 256 characters, any characters, no composition rules; longer is refused, never cut. Refused when it is on the bundled common-password list (`sane_core/auth/data/common_passwords.txt`: the 39,329 entries of 8 or more characters among the top 100,000 of SecLists' `xato-net-10-million-passwords-100000.txt`, MIT; source, cut and licence in `common_passwords.LICENSE` and `THIRD_PARTY_NOTICES`), ignoring case and outer spaces: 422 `password_too_common`. The list is read once (`lru_cache`) | 1 |
| Password change | `POST /api/v1/auth/me/password` with `current_password` and `new_password`, signed in. The current password is checked like sign-in (Argon2id, or a legacy bcrypt hash); wrong is a 403 `wrong_password` (not 401, so the screens stay signed in) and the audit row `user.password.change_fail`. The new one follows the password rules. On success it is rehashed with Argon2id, every other session of the user ends (this one stays), and `user.password.change` is recorded with the count. An account with no password (Google, Microsoft or magic link) gets a 409 `no_password`; it can't set one. Limited per client IP and per user (`RATE_LIMIT_PASSWORD_CHANGE`, `10/minute;100/hour`, like login); 404 with password sign-in off. The account page has the form (`frontend/components/account/Password_Section.tsx`) | 1 |
| Usernames | Every account has one (`users.username`, NOT NULL), unique ignoring case through the index `uq_users_username_lower` on `lower(username)`; the email stays the sign-in key and no sign-in looks an account up by username. A typed name (password sign-up, choosing one in place of a provisional one, the CLI) is 3 to 150 of `A-Z a-z 0-9 . _ -` and can't take the provisional shape (`sane_core.auth.username_rules.check_chosen_username`). Accounts without one get `user-` and 8 hex digits from `secrets`, never derived from the email. At sign-up the taken-name check (409 `username_taken`) runs before the email check, so it says nothing about which emails have accounts; it does say a name is in use, which the register rate limit bounds. `PATCH /api/v1/auth/me` accepts `username` only while it is provisional and Authentik doesn't own it (409 `username_not_editable`). A lookup then the unique index guard a race; the loser's write is undone in its own savepoint and answers `username_taken`. Changes are audited (`user.username.update`, `user.username.conflict`) with their source only, never the names. The SSO token carries `preferred_username` only once it is chosen | 1 |
| Session tokens | `secrets.token_hex(32)`, httpOnly cookie, SameSite=Lax, Secure (prod) | 1 |
| Session rotation | New token on login; invalidate on logout; expiry from `SESSION_EXPIRE_HOURS` | 1 |
| OAuth login (Google, Microsoft, Authentik) | Authorization-code + PKCE (S256) + `state`; Authlib JWKS rotation; ID-token `iss`/`aud`/`exp` enforced; Google and Authentik require `email_verified=true`; Authentik's endpoints and issuer (`<AUTH_AUTHENTIK_URL>/application/o/<slug>/`) come from settings, never discovery, and `AUTH_AUTHENTIK_REQUIRED_GROUP` refuses a token whose `groups` claim lacks it; Authentik's `preferred_username` is the account's username (`users.username`, unique ignoring case, never a sign-in key): validated (no control, format, private-use or line-separator characters), owned by Authentik (not editable in Sane), a missing or bad claim keeps the old one, a name another account has keeps the account's own and is audited as `user.username.conflict` without the names; Microsoft's and Google's are ignored, and their accounts get a random provisional name (`user-` and 8 hex digits, nothing from the email) until the person chooses one; the session keeps that `groups` claim with the time (`sessions.provider_groups`), signing in at Authentik again refreshes it on the same session with a new token, and `CurrentProviderGroups.has()` matches nothing once it is older than `PROVIDER_GROUPS_MAX_AGE_MINUTES` (15), so a removal at Authentik takes effect within that time; Microsoft authority chosen by `AUTH_MICROSOFT_ACCOUNT_TYPES` + app-side `tid` claim defense-in-depth (FR-005); email claim required on Microsoft tokens; client secrets from env | 2 |
| OAuth state cookie | Fernet-sealed httpOnly `oauth_state` cookie (10-min TTL) holds `state` + PKCE verifier (both from Authlib) + provider + `next`; redirect URI built from `APP_BASE_URL` (else first `ALLOWED_ORIGINS` entry), never the Host header; cleared on every callback path; `next` read ONLY from sealed cookie and re-validated as app-relative at use time — absolute / scheme-relative / `\`-bearing paths rejected to `/login?notice=oauth_invalid` (FR-014) | 2 |
| Two-step sign-in (TOTP) | An authenticator-app code (pyotp; 6 digits, 30 s, one step either side accepted) after every sign-in method: password, magic link, Google, Microsoft and Authentik each leave a *pending* session (`sessions.two_step_pending`) that no route treats as signed in until `POST /api/v1/auth/two-step/verify` takes a code; the token is then rotated. A pending session lasts `TWO_STEP_PENDING_MINUTES` (10). A code is refused once its time step was used (`last_used_step`), so a seen code can't be replayed. Secrets Fernet-encrypted with the connections keys (`key_version`); 10 single-use recovery codes, 80 bits each, SHA-256 at rest, shown once; new codes need a current app code; turning it off needs an app or recovery code. Code checks are rate limited per IP (`RATE_LIMIT_TWO_STEP`, `5/minute;30/hour`) and per user. Audit rows `two_step.enable`, `.disable`, `.recovery_codes.regenerate`, `.recovery_code.use`, `.sign_in.fail`, never with a code or secret. Passkeys are not built yet | 2 |
| Admins need two-step | A Sane super admin, and a group admin using an admin permission (`group.edit`, `members.invite`, `members.manage`, `audit.view`, `service_keys.manage`, or an app permission registered with `admin=True`), gets 403 `two_step_setup_required` until two-step is on; everything else, including turning it on, still works. Enforced in `sane_core.auth.two_step.require_admin_two_step` / `two_step_satisfied`, called from `check_permission` (so every `require_permission` route and the group admin pages), the `SaneAdmin` dependency (the admin pages and translation overrides), the dev tools, the admin switch, the super admin's group switch and group creation in `sane_admin` mode. With `DEMO` on, the demo seed's shared accounts are exempt and can't turn two-step on (409 `two_step_demo_account`), since one visitor's authenticator would lock the rest out. `TWO_STEP_REQUIRED_FOR_ADMINS=false` turns it off only with `ENV=test` or `development`; production refuses to start with it | 2 |
| Magic link login | Single-use `secrets.token_hex(32)`, 15-min expiry, SHA-256 hash at rest; newest-issued invalidates prior unexpired tokens for the same email; sent via pluggable provider (default: Resend); never log link tokens | 2 |
| Magic link rate limiting | Sliding window: ≤5 requests/email/hour AND ≤20/IP/hour. Exceedance returns the **identical** neutral 202 with **no** `Retry-After` header and no timing distinguisher (preserves no-enumeration per FR-009); exceedance logged as `auth.magic_link.rate_limited reason=<email_quota|ip_quota>` WITHOUT the email value (FR-013). **Per-worker in-process limiter** — multi-worker deploys multiply the effective cap by worker count; see Deploy-Time Decisions below | 2 |
| Sign-in audit log | Every login attempt emits `auth.login method=<m> outcome=<ok|refused> user_id=<id|null>` — never raw tokens, codes, state, verifiers, or passwords (FR-011). Retention is currently indefinite at v0.1.0; size-threshold alerting is HITL-tracked (see Open Items) | 2 |
| Connection credentials | Fernet-encrypted at rest, master key from env (`CONNECTIONS_MASTER_KEY`), never logged | 2 |
| Delegated tokens | Time-limited (1hr default), scoped to specific connection + requesting app | 2 |
| SSO JWTs | RS256 signed with private key from `keys/sane_sso.pem`, 15-min expiry, satellites validate via public key endpoint | 2 |
| CORS | Allowlist from `ALLOWED_ORIGINS` env. Production refuses wildcards and any http origin other than localhost (startup error) | 1 |
| Rate limits | One slowapi limiter (`sane_core.security.ratelimit`), keyed by client IP. Login `10/minute;100/hour`, register `5/minute;30/hour`, password change `10/minute;100/hour` (`RATE_LIMIT_PASSWORD_CHANGE`, also counted per user), magic-link request `30/minute` (flood guard; the FR-013 windows above do the real limiting), magic-link verify `10/minute;60/hour`, OAuth sign-in start and callback `20/minute;200/hour` (`RATE_LIMIT_OAUTH`), connecting an outside account's start and callback `20/minute;200/hour` (`RATE_LIMIT_OAUTH_CONNECT`), sending a group invite `10/minute;100/hour`, two-step codes `5/minute;30/hour` (`RATE_LIMIT_TWO_STEP`, also counted per user), each overridable (`RATE_LIMIT_*`). Over the limit: 429 in the error envelope (`rate_limited`) with `Retry-After`. Memory storage per worker by default; `RATE_LIMIT_STORAGE_URI=redis://...` shares counts. Routes opt in with `Depends(rate_limit(...))` | 1 |
| Client IP behind a proxy | `TRUSTED_PROXIES` (IPs/CIDRs). Empty by default: X-Forwarded-For is ignored and the TCP peer is the client. When the peer is trusted, the right-most X-Forwarded-For hop that isn't a trusted proxy is the client. The bundled stack instead has uvicorn (`--proxy-headers`) read the header, which is safe only because nginx sets X-Forwarded-For to `$remote_addr` rather than appending to the client's | 1 |
| CSRF | Origin check (`sane_core.security.csrf`): a POST/PUT/PATCH/DELETE whose `Origin` (or, without one, `Referer`) is not in `ALLOWED_ORIGINS` or the backend's own origin is refused with 403 `csrf_failed`. Requests with neither header (non-browser clients) pass. One explicit exemption list, `SIGN_IN_CALLBACK_PATHS`: a POST to the OAuth sign-in callback (`/api/v1/auth/oauth/{provider}/callback`) passes, because a provider answering with `response_mode=form_post` (Apple) posts it from its own page; that route checks the sealed state cookie and the PKCE verifier instead. Nothing else is exempt, not even the account-connect callback. On top of the SameSite=Lax session cookie; covers sibling subdomains and login CSRF. Chosen over tokens because it needs no frontend or plugin changes | 1 |
| Security headers (API) | Built with `secure` in `SecurityHeadersMiddleware`: strict CSP (relaxed only on dev docs), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-site` (the screens may call the API on another port or subdomain of the same site), a deny-all `Permissions-Policy` for camera/mic/geolocation/payment/usb, `X-Permitted-Cross-Domain-Policies: none`, and HSTS (1 year) in production. A header a handler set itself wins | 1 |
| Security headers (screens) | `@tortu-ai/sane-ui/security`: `middleware.ts` sets a Content-Security-Policy with a fresh nonce per request (`script-src 'self' 'nonce-…' 'strict-dynamic'`, no inline or eval scripts outside `next dev`; `default-src 'self'`, `object-src 'none'`, `base-uri 'self'`, `form-action 'self'`, `frame-ancestors 'none'`; inline styles allowed), and `next.config.ts` adds `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, a deny-all `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin` and `Cross-Origin-Embedder-Policy: credentialless` to every route and turns `X-Powered-By` off. The console adds its API, map tile server and Gravatar to `img-src`/`connect-src` (`frontend/lib/security/headers.ts`); apps extend the policy the same way (`core/ui/README.md`). Every form posts (`method="post"`), so a form submitted before its script loads keeps its fields out of the URL. Tests `frontend/test/security-headers.test.ts`, `frontend/test/forms-post.test.ts`, `ui/test/security.test.ts`, `frontend/e2e/headers.spec.ts` | 1 |
| User-typed links | `sane_core.net.validate_link` / the `SafeLink` field type: http(s) only, a host, no user name or password, no spaces or control characters, at most 2048 characters. `check_outbound_url` runs the same checks before its private-address check | 1 |
| Group isolation | A group's rows are read through `scope_to_tenant` (firewall routes) or a `/groups/{group_id}` permission check; someone outside a group gets `group_not_found` (404), the same as for a group that doesn't exist. A signed-in session's group is server-side (the session's active group); a session request naming another group in `X-Sane-Group` is refused (`group_forbidden`). A group's service key works only in its own group. Checked by the "Tenant isolation" CI job (below) | 1 |
| XSS | React escapes by default. User HTML is sanitized on write with `sane_core.security.html.sanitize_html` (nh3 allowlist) and rendered only through the `SafeHtml` component. Post bodies use the same sanitizer with a wider profile (`sane_core.render.SafeHtml`); every allowlist is defined in `sane_core/security/html.py`. ESLint (`core/frontend/eslint.config.mjs`) fails on `dangerouslySetInnerHTML`, `innerHTML`/`outerHTML` assignment, `insertAdjacentHTML`, `document.write` and `javascript:` URLs; Semgrep rules in `.semgrep/xss.yml` cover the same plus Python HTML sinks. See User HTML below | 1 |
| SQL injection | SQLAlchemy ORM and Core expressions. The few `text()` statements are fixed strings with bound parameters (demo, migrations), apart from one `CREATE SCHEMA` whose name is checked against `[a-z][a-z0-9_]*` first; `tests/test_asvs_core.py::test_sql_text_is_never_built_from_input` checks it | All |
| Error responses | `HTTPException` with `{"detail": "..."}` — never expose stack traces | 1 |
| Dependency audit | `pip-audit` (Python) + `pnpm audit` (Node, high or critical) on every PR and push to main + weekly scheduled run (`sec-continuous.yml`). Time frames for fixing what they find: [Fixing vulnerable dependencies](#fixing-vulnerable-dependencies) | 1 |
| Secrets in git | gitleaks on every PR (its commits) and push (the pushed commits); the whole history on the weekly run and before a release. Made-up values in test code are allowed by `.gitleaks.toml` (test folders and the exact fake values), so a full-history scan stays green; other reviewed false positives are listed in `.gitleaksignore` | 1 |
| Static analysis | Semgrep with the community rules (github.com/semgrep/semgrep-rules at a pinned commit, no account) plus the repo's own `.semgrep/` rules, on every PR and push; ERROR-severity security rules that are not audit rules, and every ERROR-severity rule of the repo's own, fail the build, the rest are listed in the job summary | 1 |
| Image scan | Trivy on the backend and frontend images before a release (`sec-release.yml`, called by `release.yml`), failing on HIGH or CRITICAL vulnerabilities that have a fix | 1 |
| Plugin isolation | Plugins declare required connections; Sane enforces scope at delegation time | 4 |
| Secrets in logs | Never log tokens, passwords, cookie values, or decrypted credentials, and no emails at INFO. The structlog pipeline (`sane_core.observability`) also redacts structured keys that look like secrets (password, token, secret, cookie, authorization, api key, DSN) and `email` at INFO and above. uvicorn's access log is off (it prints query strings, e.g. an OAuth `code`); Sane's own access line logs method, route template, status and duration only. httpx request lines are raised to WARNING | All |
| Error tracking | sentry-sdk to GlitchTip only when `SENTRY_DSN` is set: `send_default_pii=False`, no local variables, no request bodies, and query strings and cookies dropped in `before_send` | 1 |

---

## User HTML

React escapes every string it renders, so most screens need nothing. When an
app has to accept HTML from users (a rich-text field, a pasted snippet), it
follows one path:

1. **Sanitize on write.** Run the value through
   `sane_core.security.html.sanitize_html` before it is stored, for example
   in the request model:

   ```python
   from typing import Annotated
   from pydantic import AfterValidator, BaseModel
   from sane_core.security.html import sanitize_html

   class NoteIn(BaseModel):
       body_html: Annotated[str, AfterValidator(sanitize_html)]
   ```

   The default allowlist keeps basic formatting only (paragraphs, headings,
   bold, italic, underline, strike, code, quotes, lists, line breaks) and
   links. Links keep `href` only for `http`, `https` and `mailto` (relative
   and `//host` URLs are dropped) and always get
   `rel="noopener noreferrer nofollow"`. There are no `style`, `class` or
   `id` attributes, no event handlers and no `<script>`, `<style>`, `<svg>`,
   `<iframe>` or forms. Images are off by default (an image URL tells its
   host who viewed the page); `sanitize_html(value, allow_images=True)` keeps
   `<img>` with an `https` source. Sanitizing is done by `nh3` (Rust
   `ammonia`), which parses the HTML the way a browser does.

2. **Brand it at the API layer.** In `core/frontend/lib/api`, type the
   response field as `SanitizedHtml` (`lib/security/sanitized-html.ts`).
   That is the only place a value gets the brand; ESLint refuses a cast to
   `SanitizedHtml` anywhere else.

3. **Render with `SafeHtml`.** `<SafeHtml html={note.body_html} />`
   (`components/security/SafeHtml.tsx`) is the one component allowed to use
   `dangerouslySetInnerHTML`, through an `eslint-disable` comment that says
   why. Everywhere else the XSS lint rules fail the build.

There is one sanitizer, `sane_core.security.html.sanitize`, and every
allowlist is defined in that module as a named profile:

- `USER_HTML` (`sanitize_html`, above; `USER_HTML_WITH_IMAGES` with
  `allow_images=True`) for HTML a user typed.
- `POST_BODY` for post bodies (`/api/v1/sane/content`), used by
  `sane_core.render.SafeHtml` and `sane_core.render.sanitize_html`.
  `SafeHtml` sanitizes on every model validation. On top of `USER_HTML` it
  keeps images (`http`, `https`, `mailto` and relative sources, as before), tables with
  `colspan`/`rowspan`/`scope`, `figure`/`figcaption`,
  `div`/`span`/`mark`/`small`/`abbr`, and relative links (`/path`, `?q`,
  `#id`).

Both profiles keep `title` and `lang` on every allowed tag (nh3 does this
and has no switch for it), drop comments, set
`rel="noopener noreferrer nofollow"` on every link, and drop a link or image
URL that starts with two slashes or backslashes (`//host`, `/\host`), which
a browser follows to another site although it reads as relative. New
user-HTML fields use `sanitize_html`; a new kind of HTML gets a new profile
in `sane_core/security/html.py`, never its own `nh3.clean` call.

### The gates

- **ESLint** (`core/frontend/eslint.config.mjs`, run by `pnpm lint` in CI):
  `react/no-danger` plus `no-restricted-syntax` patterns for
  `dangerouslySetInnerHTML` on any element or in a props object,
  `innerHTML`/`outerHTML` assignment, `insertAdjacentHTML`,
  `document.write`/`writeln`, `javascript:` URLs in `href`, `src`, `action`,
  `formAction` and `xlinkHref`, and casts to `SanitizedHtml` outside
  `lib/api` and tests. `test/xss-gate.test.ts` lints sample code with the
  real config, so dropping a rule fails the unit tests.
- **Semgrep** (`.semgrep/xss.yml` at the repo root): the same frontend rules,
  plus Python ones for `HTMLResponse` built from an f-string, `.format()`,
  `%` or concatenation, Jinja2 `autoescape=False`, and `markupsafe.Markup()`
  on a non-literal. Run it with `semgrep scan --config .semgrep/ --error`.
  A finding that is safe gets a `nosemgrep: <rule-id>` comment with the
  reason next to it (the CLI scaffold renderer is one: it writes source
  files, not HTML). `core/backend/tests/test_semgrep_rules.py` checks that
  the file parses. The Semgrep job in `sec-continuous.yml` loads `.semgrep/`
  beside the pinned community rules on every PR and push, and any
  ERROR-severity finding from it fails the job.

---

## Secret Management

- Never hardcode secrets. Use environment variables or a secret manager.
- Required secrets validated at startup (`sane_core/config.py`). Missing → startup fails loudly.
- Sane refuses to start (outside `ENV=test`) when no sign-in method works once the plugins are loaded, e.g. `AUTH_PASSWORD_ENABLED=false` with the oauth-connect plugin disabled, or with no OAuth provider configured and no mail backend for magic links (`sane_core.auth.methods`).
- Rotate any secret that may have been exposed (committed to git, leaked in logs, shared insecurely).
- `CONNECTIONS_MASTER_KEY` is the most sensitive secret — losing it makes every stored Connection credential unrecoverable. Back it up independently of the database backups, on different media (the restic backups in [BACKUPS.md](BACKUPS.md) don't hold it, and `RESTIC_PASSWORD` needs the same care).

---

## Deploy-Time Decisions

These are choices the operator must make (or accept the default for) at deploy time. They are not bugs — they are properties of the implementation that an SEC-aware deploy needs to consider.

### Magic-link rate limiter — per-worker, in-process

The FR-013 rate limiter (`backend/sane_core/auth/magic_link.py` `_SlidingWindow`) keeps its counters **in the worker process's memory**. In a multi-worker uvicorn deployment (the prod default), the effective cap is `configured_limit × num_workers` because each worker enforces its own slice. The pinned options:

- **(a) Pin one worker** — simplest; reduces throughput. Acceptable for low-traffic apps.
- **(b) Shared store (Redis)** — true global limit; adds a runtime dependency and an ADR.
- **(c) Accept and document** — current default. The rate limiter is "best effort per worker" and the operator is informed.

This decision is open for HPO + SEC review (HITL gate). The default is (c) with this paragraph as the documentation hook.

### Plugin host — in-process error isolation, not a sandbox

The plugin host (feature 002, ADR_S0013) isolates plugins with **in-process error boundaries** at four seams — load, socket dispatch, plugin routes, and shutdown. A plugin that raises is recorded `failed` (or its fulfiller outcome `ok=false`) with a **secret-free summary** (exception class + message + last frame, ≤500 chars, never locals — plugins handle decrypted credentials, FR-015); plugin-route exceptions surface as an attributed 500 with no stack trace. What this is **not**:

- **Not a resource sandbox.** A plugin can still consume unbounded CPU/memory, block the event loop, or exhaust file handles — it runs in the same process as the host.
- **Not a security boundary against hostile code.** The threat model is *buggy vetted code*. A pinned plugin executes with the host's full privileges, including access to decrypted credentials handed to it via `FulfillerContext`.
- **Trusted-pinned-package assumption.** The `[tool.sane.plugins]` pin allow-list is a supply-chain control (installed ≠ active; exact versions or audited git refs), not a code audit. Operators should pin only packages they trust as much as sane-core itself.

Process-level isolation (subprocess/WASM) was considered and deferred (ADR_S0013 Alternative C); it becomes worth revisiting if third-party plugins from untrusted authors ever enter scope. This disclosure mirrors the per-worker-limiter pattern above (FR-016).

### Audit-log retention

`auth.login` and `auth.magic_link.rate_limited` lines flow through Python's `logging` module to whatever sink the deploy configures (stdout by default in Docker). At v0.1.0, **retention is indefinite** — there is no rolling-window or archival policy. Operators on resource-constrained hosts should plan a size-threshold alert (suggested defaults: 100k DB rows / 10k log entries per day) and a rotating-file or log-shipper integration. A formal rolling-window policy is future work.

---

---

## Fixing vulnerable dependencies

> **Proposed, for Doug to confirm.** The time frames below are a proposal
> written to close ASVS V15.1.1; they take effect once Doug confirms them.

How fast a known vulnerability in a third-party component (a Python or Node
package, a base image, a bundled tool) is fixed depends on its severity.
The clock starts when the finding is known: an audit job reports it
(`pip-audit` and `pnpm audit` in `sec-continuous.yml`, on every pull request
and push and weekly; Trivy on the images in `sec-release.yml`, before a
release), an advisory is published, or someone reports it. Severity is the advisory's (CVSS or GitHub's rating); raise it when Sane
uses the vulnerable code in a way that makes it worse, and write down why.

| Severity | Fixed within | Release |
|---|---|---|
| Critical | 7 days | Blocks a release |
| High | 30 days | Blocks a release |
| Medium | 90 days | Doesn't block |
| Low | At the next routine update | Doesn't block |

- **Blocks a release** is the existing gate: HIGH and CRITICAL audit
  findings fail the build, and Trivy fails the release on HIGH or CRITICAL
  image findings that have a fix (`sec-release.yml`).
- **Fixed** means upgraded to a version without the vulnerability, or the
  vulnerable code removed. When no fix exists yet, record the finding, any
  mitigation, and the date to look again (at most the time frame above);
  an ignore in an audit tool's config carries that date and the reason.
- **Routine updates:** outside of fixes, dependencies are reviewed and
  updated at least once a month (proposed with the table above), so no
  package falls far behind and a fix never needs a large jump.
- Apps built on Sane follow the same time frames for their own
  dependencies, unless their own security document says otherwise.

---

## Pre-Commit Checklist

Before every commit (see `CLAUDE.md` for the full checklist):

- [ ] No hardcoded secrets (API keys, passwords, tokens)
- [ ] All user inputs validated with Pydantic or Zod
- [ ] SQL parameterized (no string concatenation) — SQLAlchemy ORM enforces this
- [ ] XSS prevention: React escapes by default; user HTML goes through `sanitize_html` on write and `SafeHtml` on render, never `dangerouslySetInnerHTML` (see User HTML)
- [ ] CSRF protection for state-changing endpoints (session cookie + same-site attribute)
- [ ] Authentication/authorization verified — every protected route checks `get_current_user`
- [ ] Rate limiting on auth endpoints and any other unauthenticated write (`Depends(rate_limit(...))`)
- [ ] Error messages don't leak internals (no stack traces, no DB errors, no path disclosure)

---

## Security Response Protocol

If a security issue is discovered:

1. **Stop.** Do not ship.
2. Report it privately, as [`../../SECURITY.md`](../../SECURITY.md) says.
3. Find the root cause and how to fix it.
4. Fix CRITICAL/HIGH findings before continuing.
5. Rotate any exposed secret.
6. Review the rest of the codebase for the same class of vulnerability.
7. Add a regression test.

---

## Threat Model (Phase 1)

**In scope:**
- Unauthenticated attacker attempting to access authenticated routes
- Malicious login attempts (brute force, credential stuffing)
- Session hijacking via cookie theft (XSS, network capture)
- SQL injection via user-supplied input

**Out of scope (yet):**
- Supply-chain compromise of dependencies (mitigated via audit workflows)
- Cloud infrastructure attacks (deferred until production deploy)
- Plugin isolation (Phase 4)
- SSO JWT forgery (Phase 2 — see Phase 2 threat model when added)

---

## CI/CD Security

- `pip-audit` runs on every push to `main` + weekly cron
- `pnpm audit` runs on every push to `main` + weekly cron
- Any HIGH/CRITICAL finding fails the build; time frames for fixing findings: [Fixing vulnerable dependencies](#fixing-vulnerable-dependencies)
- Dependabot security updates are on; routine version updates are off, and every upgrade still gets manual review
- OpenSSF Scorecard (`scorecard.yml`) runs weekly and on every push to `main`, and publishes its score
- zizmor (`zizmor.yml`) audits the workflows themselves on every change to `.github/` + weekly cron; findings go to the Security tab
- **Tenant isolation** (`core.yml` job "Tenant isolation", from the reusable
  `.github/workflows/tenant-isolation.yml`) runs only the tests marked
  `isolation` (`uv run pytest -m isolation`) and fails on any failure or if
  none are found. Everything in `core/backend/tests/isolation/` is marked
  automatically. The suite finds Sane's group-scoped routes from the app
  itself (`tests/isolation/routes.py`): any route with `{group_id}` or
  `{tenant_id}` in its path is probed from outside the group (refused,
  nothing of the other group in the answer, the other group's rows
  unchanged), with spoofed group, user and forwarded-for headers, with
  tenancy off and behind the firewall. A route that picks its group any other
  way (request body, firewall scope, service key) fails the job until it has
  a hand-written probe listed in `EXPLICIT_PROBES`. The full backend job runs
  these tests too, so they still count toward coverage. Branch protection
  should list "Tenant isolation / Tenant isolation" as a required check.

---

*Last updated: 2026-04-18. Extend as modules ship — Phase 2 will add Connections Hub specifics, Phase 4 will add plugin sandbox model.*
