<!-- SPDX-License-Identifier: Apache-2.0 -->

# DEPLOY — sane-core on a Digital Ocean Droplet

> **Audience.** A 78V operator deploying sane-core to a fresh Digital Ocean
> Droplet for the first time. This is the MVP path — single host, Docker
> Compose, Let's Encrypt TLS inside the stack, containerized Postgres.
> Multi-host, managed Postgres, and CDN fronting are deliberately out of
> scope and tracked for a future release.

> **What this gets you.** A `https://<DOMAIN>` URL serving the sane-core
> stack with auth working end-to-end: Google OAuth, magic-link via Resend,
> and email + password.

Placeholders used throughout — substitute your real values when running
commands:

- `<DOMAIN>` — the public hostname (e.g. `sane.example.com`)
- `<DROPLET_IP>` — the public IPv4 of the droplet
- `<OPERATOR_EMAIL>` — your contact email (used for Let's Encrypt)
- `<DEPLOY_USER>` — the non-root user you create on the droplet (e.g. `sane`)

---

## 1. Prerequisites

Before you touch the droplet, have the following ready. None of this work
happens inside the repo:

| Item | Where | What you need |
| --- | --- | --- |
| **DO account** | https://cloud.digitalocean.com | Billing set up, SSH key added to your account |
| **Domain** | Your registrar (Cloudflare, Porkbun, etc.) | An A record pointing `<DOMAIN>` at `<DROPLET_IP>`. We'll add this in step 3. |
| **Google OAuth client** (OA-A2) | https://console.cloud.google.com → APIs & Services → Credentials | OAuth 2.0 Client ID (type: Web application). Authorized redirect URI: `https://<DOMAIN>/api/v1/auth/oauth/google/callback`. Save the Client ID + Client Secret. |
| **Resend account** (OA-A3) | https://resend.com | Create account, verify your sender domain (DNS records — SPF + DKIM), generate an API key. The free tier (3k emails/mo) covers MVP. |
| **Local SSH client** | Your laptop | `ssh-add` has your DO key loaded |

If any of those items is missing the deploy will work up to the auth-test
step but a Google sign-in or magic-link delivery will fail loudly with a
clear error in the backend logs.

---

## 2. Droplet provisioning

Create the droplet from the DO control panel or `doctl`:

- **Image:** Ubuntu 24.04 LTS x64
- **Plan:** Basic, Regular CPU, **$12/mo (2 GB RAM / 1 vCPU / 50 GB SSD)**.
  - Rationale: builds the Next.js and FastAPI containers with headroom for
    Postgres. The $6/mo 1 GB plan OOMs during `pnpm build`. Upgrade path
    is `doctl compute droplet-action resize <id> --size s-2vcpu-4gb` later.
- **Region:** Closest to your users (e.g. `nyc3`, `sfo3`, `ams3`)
- **Authentication:** Your SSH key from prerequisites
- **Hostname:** Anything — `sane-prod-01` is conventional

Once it's up, note `<DROPLET_IP>` and SSH in as root:

```bash
ssh root@<DROPLET_IP>
```

### Create a non-root deploy user

```bash
adduser <DEPLOY_USER>            # set a strong password
usermod -aG sudo <DEPLOY_USER>
rsync --archive --chown=<DEPLOY_USER>:<DEPLOY_USER> ~/.ssh /home/<DEPLOY_USER>
```

Confirm you can SSH in as the new user (open a SECOND terminal — never
close the root session until you're sure):

```bash
ssh <DEPLOY_USER>@<DROPLET_IP>
```

### Firewall (ufw)

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp    # SSH
sudo ufw allow 80/tcp    # HTTP (Let's Encrypt + redirect to HTTPS)
sudo ufw allow 443/tcp   # HTTPS
sudo ufw enable
sudo ufw status
```

The status output should list 22, 80, 443 as ALLOW and everything else
implicitly denied.

---

## 3. DNS

In your registrar, add an A record:

| Type | Name | Value | TTL |
| --- | --- | --- | --- |
| A | `<DOMAIN>` (or `@` for apex) | `<DROPLET_IP>` | 300 |

Verify propagation before continuing (otherwise Let's Encrypt will fail in
step 7):

```bash
dig +short <DOMAIN>
# Should print <DROPLET_IP>
```

---

## 4. Host setup — Docker engine + compose plugin

SSH in as `<DEPLOY_USER>` and install Docker per the official Ubuntu
instructions:

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg

sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io \
                        docker-buildx-plugin docker-compose-plugin

sudo usermod -aG docker $USER
```

Log out and back in so the docker group takes effect, then verify:

```bash
docker --version
docker compose version
docker run --rm hello-world
```

The `hello-world` test confirms the daemon is up AND your user can talk
to it without `sudo`.

---

## 5. Code + secrets layout on the host

Clone the Sane monorepo into `/opt/sane`. sane-core lives in its `core/`
folder; lay out the secrets file there:

```bash
sudo mkdir -p /opt/sane
sudo chown <DEPLOY_USER>:<DEPLOY_USER> /opt/sane

git clone https://github.com/tortu-community/sane.git /opt/sane
cd /opt/sane/core
```

Copy the secrets template and choose where secrets live:

```bash
cp .env.example .env
chmod 600 .env
nano .env    # or your editor of choice
```

In `.env`, set `APP_ENV=prod` and pick where the secrets come from:

- **Keep the values in `.env`** (`SECRETS_PROVIDER=env`): fill in the empty
  secrets below in the file itself.
- **Connect 1Password** (`SECRETS_PROVIDER=1password`): leave the secrets
  empty, set `OP_VAULT` to the vault's ID, install the `op` CLI on the
  droplet and export a service account token as `OP_SERVICE_ACCOUNT_TOKEN`
  for the deploy user. Each secret is read from the item
  `sane-core-prod-<key name>` (field `credential`), e.g.
  `sane-core-prod-secret-key`, when a command starts; nothing is written to
  disk.
- **Another provider** (`SECRETS_PROVIDER=sops`, for an encrypted file,
  `SECRETS_PROVIDER=fnox`, for one of the managers fnox reaches,
  `bitwarden`, `google`, `infisical` or `keeper` for those managers, or any
  provider plugin; `keychain` is for laptops, not servers): install the plugin into `.sane/secrets`, pin it in
  `[tool.sane.secrets]` and set its settings, as
  [docs/SECRETS_PROVIDERS.md](../docs/SECRETS_PROVIDERS.md) and the plugin's
  README say. Run `scripts/with-secrets.sh --check` before deploying.

Every command that needs the secrets runs through `scripts/with-secrets.sh`
(see `.env.example`). `docker-compose.prod.yml` fixes `ENV=production` and
`DEBUG=false` itself.
With 1Password, run *every* `docker compose -f docker-compose.prod.yml …`
command through it (even `logs` and `ps`), because compose checks
`POSTGRES_PASSWORD` and `DOMAIN` before it does anything.

**Upgrading a host set up before this change:** rename the old file and add
the switch, then deploy as usual:

```bash
mv .env.production .env
printf 'SECRETS_PROVIDER=env\nSECRETS_APP=sane-core\nAPP_ENV=prod\n' >> .env
```

The SSO signing key stays a file under `keys/` (below), not a secret in `.env`.

**Generate the two random secrets right on the droplet** (you'll need
Python — it's already on Ubuntu 24.04), then put them in `.env` or in
1Password:

```bash
# SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(64))"

# CONNECTIONS_MASTER_KEY  (requires python3-cryptography)
sudo apt-get install -y python3-cryptography
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Required fields (refer to `.env.example` for the full list with inline
comments):

- `DOMAIN=<DOMAIN>`
- `LETSENCRYPT_EMAIL=<OPERATOR_EMAIL>`
- `SECRET_KEY=<generated>`
- `CONNECTIONS_MASTER_KEY=<generated>`
- `POSTGRES_PASSWORD=<strong password>`
- `ALLOWED_ORIGINS=https://<DOMAIN>`
- `AUTH_GOOGLE_CLIENT_ID=<from Google console>`
- `AUTH_GOOGLE_CLIENT_SECRET=<from Google console>`
- `RESEND_API_KEY=<from resend.com>`
- `EMAIL_FROM=login@<your verified sender domain>`

Optional (plugin host, sane-core 0.4.0+; defaults are fine for a stock
deploy — see `.env.example` for inline docs):

- `SANE_PLUGINS_DISABLED=<id,...>` — skip named plugins (built-ins included)
  without uninstalling them
- `SANE_PYPROJECT_PATH=<path>` — override where the host reads the
  `[tool.sane.plugins]` pin allow-list
- `ADMIN_RESTART_ENABLED=true` — turn on the Restart button at
  `/admin/plugins`, which unloads plugins switched off in settings. Only
  behind a supervisor that starts the app again (`restart: unless-stopped`
  in the compose files)

### SSO signing key

The backend expects an RS256 private key at `./keys/sane_sso.pem` for
issuing JWTs to Tier 1 satellite apps. Generate it before first boot:

```bash
mkdir -p /opt/sane/core/keys
openssl genrsa -out /opt/sane/core/keys/sane_sso.pem 2048
chmod 600 /opt/sane/core/keys/sane_sso.pem
```

---

## 6. First deploy — bring the stack up (HTTP only, no TLS yet)

We bring the stack up over plain HTTP first so Let's Encrypt can satisfy
its HTTP-01 challenge against a working webroot. We'll switch on TLS in
the next step.

Temporarily disable the HTTPS server block so nginx doesn't fail when
the cert files don't yet exist:

```bash
cd /opt/sane/core
# Comment out everything in the HTTPS server config until cert issuance:
sudo sed -i 's/^/# /' deploy/docker/nginx.https.conf
```

Build and start the stack:

```bash
scripts/with-secrets.sh docker compose -f docker-compose.prod.yml up -d --build
```

This will:

1. Build the backend and frontend images (first build takes 3–5 minutes)
2. Start Postgres + run Alembic migrations (via the backend entrypoint)
3. Start nginx on `:80` serving the ACME challenge directory

Tail logs to confirm everything came up:

```bash
docker compose -f docker-compose.prod.yml logs -f
```

Look for:

- `postgres` — `database system is ready to accept connections`
- `backend` — `[entrypoint] Migrations up to date.` then
  `Uvicorn running on http://0.0.0.0:8000`
- `frontend` — `Ready in NNNms`
- `nginx` — no errors; idle

Quick check from the droplet:

```bash
curl -sS http://localhost/api/v1/health
# {"status":"ok","version":"..."}
```

If you don't see `status: ok`, **stop here** and debug. Common causes:

- Missing required env var — Pydantic Settings raises a clear
  `ValidationError` in the backend logs.
- Postgres password mismatch (the password lives in two places: the
  postgres service env and the DATABASE_URL composed in compose — but
  both read `${POSTGRES_PASSWORD}`, so if you set it once you set it for both).
- Port 80 already in use on the host (Ubuntu sometimes ships a default
  nginx). `sudo systemctl stop nginx && sudo systemctl disable nginx`.

---

## 7. TLS — Let's Encrypt issuance

Issue the cert via the certbot sidecar using the HTTP-01 challenge served
by the running nginx:

```bash
docker compose -f docker-compose.prod.yml run --rm --entrypoint "" certbot \
  certbot certonly --webroot \
    --webroot-path=/var/www/certbot \
    --email <OPERATOR_EMAIL> \
    --agree-tos --no-eff-email \
    -d <DOMAIN>
```

You should see:

```
Successfully received certificate.
Certificate is saved at: /etc/letsencrypt/live/<DOMAIN>/fullchain.pem
Key is saved at:         /etc/letsencrypt/live/<DOMAIN>/privkey.pem
```

If issuance fails:

- **DNS issue** — `dig +short <DOMAIN>` must return `<DROPLET_IP>`. Propagation can take up to 24h depending on registrar TTLs.
- **Port 80 not reachable** — confirm `ufw status` allows 80/tcp and nginx is listening (`docker compose ps`).
- **Rate limit** — Let's Encrypt limits 5 failed validations per hostname per hour. Wait it out, don't re-run on a loop.

### Render the HTTPS server block with your DOMAIN and re-enable it

The HTTPS config references the cert path under `/etc/letsencrypt/live/<DOMAIN>/`,
so substitute your real domain in:

```bash
cd /opt/sane/core
# Restore the file from git, then substitute <DOMAIN>:
git checkout deploy/docker/nginx.https.conf
sed -i "s/\${DOMAIN}/<DOMAIN>/g" deploy/docker/nginx.https.conf
```

Reload nginx so it picks up the HTTPS server block:

```bash
docker compose -f docker-compose.prod.yml restart nginx
```

Verify the cert from your laptop:

```bash
curl -vsS https://<DOMAIN>/api/v1/health 2>&1 | grep -E '(status|HTTP/|SSL)'
# {"status":"ok",...}
# HTTP/2 200
# SSL connection using TLSv1.3
```

> **Note on `git checkout`.** The `sed -i 's/^/# /' deploy/docker/nginx.https.conf`
> in step 6 leaves an in-tree modification. The `git checkout` in step 7
> reverts it. Going forward, treat `deploy/docker/nginx.https.conf` as
> "templated at deploy time" — if you need to redeploy from scratch, repeat
> the sed/checkout dance.

---

## 8. Smoke test

From your laptop (not the droplet), confirm the stack is reachable and
auth is wired correctly. There's a helper script:

```bash
# From your laptop, inside a sane-core checkout:
./scripts/deploy-smoke-test.sh https://<DOMAIN>
```

That script hits `/api/v1/health` and `/api/v1/auth/providers` and validates
the response shapes. It exits non-zero on any failure.

Manual smoke test, if you prefer:

```bash
# Health
curl -sS https://<DOMAIN>/api/v1/health
# {"status":"ok","version":"..."}

# Auth providers — should list password + magic_link + google
curl -sS https://<DOMAIN>/api/v1/auth/providers
# {"password":true,"magic_link":true,"oauth":["google"]}
```

In a browser:

1. Open `https://<DOMAIN>` → you should see the login screen.
2. Click "Continue with Google" → completes the OAuth round trip → lands you logged in.
3. Sign out, click "Send me a magic link" → enter your email → check inbox → click link → logged in.

If any of those fail, check the backend logs:

```bash
ssh <DEPLOY_USER>@<DROPLET_IP>
cd /opt/sane/core
docker compose -f docker-compose.prod.yml logs backend --tail=200
```

---

## 9. Operational notes

### Logs

All container logs go to the Docker daemon and are accessible via:

```bash
docker compose -f docker-compose.prod.yml logs -f               # all services, follow
docker compose -f docker-compose.prod.yml logs -f backend       # just backend
docker compose -f docker-compose.prod.yml logs --tail=200 nginx # last 200 nginx lines
```

For longer retention, configure Docker's log driver in `/etc/docker/daemon.json`:

```json
{
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "5"
  }
}
```

Restart the docker daemon after editing: `sudo systemctl restart docker`.

### Restart policy

All services are configured with `restart: unless-stopped`. They'll come
back automatically after a host reboot or container crash. To pause the
stack manually:

```bash
docker compose -f docker-compose.prod.yml stop      # stop, don't remove
docker compose -f docker-compose.prod.yml start     # restart stopped containers
docker compose -f docker-compose.prod.yml down      # stop AND remove (keeps volumes)
```

### Migrations

Migrations run automatically via `deploy/docker/entrypoint.backend.sh` on
every backend start (`alembic upgrade head`). To inspect history:

```bash
docker compose -f docker-compose.prod.yml exec backend alembic history
docker compose -f docker-compose.prod.yml exec backend alembic current
```

### Backups

The production stack has a restic backup sidecar (the `backup` service): once
a day it backs the database and the uploaded files up into a repository off
the droplet, prunes old snapshots, and can restore and check a snapshot. Turn
it on with `COMPOSE_PROFILES=backup`, `RESTIC_REPOSITORY` and
`RESTIC_PASSWORD` in `.env`. Setup, running it by hand, the restore test and
recovery are in [docs/BACKUPS.md](docs/BACKUPS.md).

A one-off dump before a risky step (an upgrade, a rollback) still works too:

```bash
docker compose -f docker-compose.prod.yml exec -T postgres \
  pg_dump -U sane sane | gzip > /opt/sane/core/backups/sane-$(date +%Y%m%d-%H%M%S).sql.gz
```

### Certificate renewal

The `certbot` sidecar wakes every 12h and runs `certbot renew`. nginx
doesn't auto-reload, so after a renewal kick it manually (or on a cron):

```bash
docker compose -f docker-compose.prod.yml exec nginx nginx -s reload
```

To see whether a cert is close to expiring:

```bash
docker compose -f docker-compose.prod.yml exec certbot certbot certificates
```

---

## 10. Upgrade procedure

This is the substrate version of the doctrinal `flag → verify → fix → adopt`
procedure (per S0001):

```bash
ssh <DEPLOY_USER>@<DROPLET_IP>
cd /opt/sane/core

# 1. FLAG — note the version you're moving to:
git fetch --tags

# 2. VERIFY — read the CHANGELOG for the target tag:
git show vX.Y.Z:CHANGELOG.md | head -50

# 3. FIX — pull, rebuild, re-up:
git checkout vX.Y.Z
scripts/with-secrets.sh docker compose -f docker-compose.prod.yml up -d --build

# 4. ADOPT — smoke-test, then watch logs for 5 minutes:
./scripts/deploy-smoke-test.sh https://<DOMAIN>
docker compose -f docker-compose.prod.yml logs -f
```

If the smoke test fails, see **Rollback** below.

---

## 11. Rollback

If the upgrade misbehaves, roll back to the prior tag:

```bash
cd /opt/sane/core
git checkout <PREVIOUS_TAG>
scripts/with-secrets.sh docker compose -f docker-compose.prod.yml up -d --build
```

If the new version applied an Alembic migration that the old version
can't read, you'll also need to restore Postgres from the most recent
backup BEFORE running the rollback `up -d`: restore a restic snapshot taken
before the upgrade (docs/BACKUPS.md, "Recover"), or load a one-off dump:

```bash
# Restore the latest dump
gunzip -c /opt/sane/core/backups/sane-YYYYMMDD.sql.gz \
  | docker compose -f docker-compose.prod.yml exec -T postgres psql -U sane sane
```

Migrations are designed to be forward-compatible where possible, but
schema-breaking changes will be called out in the release CHANGELOG.

---

## 12. Operator pre-flight checklist

Before kicking off the deploy, confirm:

- [ ] DO droplet exists ($12 plan, Ubuntu 24.04, your SSH key)
- [ ] `<DOMAIN>` A record points at `<DROPLET_IP>` (confirmed via `dig`)
- [ ] Google OAuth client created with redirect URI
      `https://<DOMAIN>/api/v1/auth/oauth/google/callback`
- [ ] Resend account active, sender domain verified, API key generated
- [ ] ufw allows 22, 80, 443 only
- [ ] Non-root deploy user created and SSH-accessible
- [ ] Docker engine + compose plugin installed and user is in `docker` group
- [ ] `/opt/sane/core/.env` populated (or pointed at 1Password) and `chmod 600`
- [ ] `/opt/sane/core/keys/sane_sso.pem` exists and `chmod 600`
- [ ] Backups set up (docs/BACKUPS.md) and the restore test passes
- [ ] Stack came up clean (`docker compose ps` shows all healthy)
- [ ] TLS cert issued and HTTPS endpoint returns `200`
- [ ] Smoke test passes: `./scripts/deploy-smoke-test.sh https://<DOMAIN>`

When every box is ticked you are deployed.

---

*Last updated: 2026-07-04 — verified against v0.4.0 (plugin-host env vars
noted; paths/commands already carried the sane-* names from the v0.3.0
rename). Runbook first written 2026-06-17 for the v0.2.0 deployment MVP.
Single-host, container-managed TLS, single uvicorn worker. Multi-host,
managed Postgres, and CDN fronting are future-release questions.*
