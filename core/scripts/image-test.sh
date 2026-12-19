#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Checks a built backend image (deploy/docker/Dockerfile.backend) by running it:
#   - a real HEIC photo uploaded to /api/v1/auth/me/picture comes back as
#     WebP, both sizes (HEIC is on in the image, decode only: ADR_S0020)
#   - deploy/docker/image_check.py, inside the running app after that upload:
#     libheif decodes with libde265 only and has no encoder, and every shared
#     library the app links or has loaded is listed with its licence; any GPL
#     one fails the check
# Needs docker; starts its own Postgres container and network, and removes
# them afterwards. CI runs it on the image the "Docker builds" job built.
#
#   scripts/image-test.sh                  # IMAGE=sane-backend:ci
#   IMAGE=sane-backend:dev scripts/image-test.sh
set -euo pipefail

core="$(cd "$(dirname "$0")/.." && pwd)"
image="${IMAGE:-sane-backend:ci}"
pg_image="${POSTGRES_IMAGE:-postgres:16}"
port="${PORT:-18000}"
name="sane-image-test-$$"
base="http://127.0.0.1:$port"
origin="http://localhost:3000"
photo="$core/backend/tests/users/fixtures/phone.heic"
work="$(mktemp -d)"

cleanup() {
    status=$?
    if [[ $status -ne 0 ]]; then
        echo "--- backend logs" >&2
        docker logs --tail 80 "$name-backend" >&2 || true
    fi
    docker rm -f "$name-backend" "$name-db" >/dev/null 2>&1 || true
    docker network rm "$name" >/dev/null 2>&1 || true
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT

fail() {
    echo "FAIL: $*" >&2
    exit 1
}
step() { echo; echo "=== $*"; }

step "Start Postgres and the backend image ($image)"
docker network create "$name" >/dev/null
docker run -d --name "$name-db" --network "$name" -e POSTGRES_PASSWORD=postgres \
    "$pg_image" >/dev/null
# Over TCP: the image's first-run setup starts a temporary server on the
# Unix socket only, then restarts, so a socket check can pass too early.
ready=""
for _ in $(seq 1 60); do
    if docker exec "$name-db" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 1
done
[[ -n $ready ]] || fail "Postgres did not start"

# Test values only: ENV=test (no Secure cookies over http, no master key).
docker run -d --name "$name-backend" --network "$name" -p "127.0.0.1:$port:8000" \
    -e ENV=test -e DEBUG=false \
    -e SECRET_KEY="image-test-$RANDOM-not-a-real-secret-0000000000000000000000000000" \
    -e DATABASE_URL="postgresql+asyncpg://postgres:postgres@$name-db:5432/postgres" \
    -e ALLOWED_ORIGINS="$origin" \
    -e REGISTRY_HEALTH_INTERVAL_SECONDS=0 -e I18N_OVERRIDES_REFRESH_SECONDS=0 \
    -v "$core/deploy/docker/image_check.py:/opt/image_check.py:ro" \
    "$image" >/dev/null
ready=""
for _ in $(seq 1 90); do
    if curl -fsS "$base/api/v1/health" >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 1
done
[[ -n $ready ]] || fail "the backend did not become healthy"

step "Upload a HEIC photo to the profile picture route"
code=$(curl -sS -o "$work/register.json" -w '%{http_code}' -c "$work/jar" \
    -H "Origin: $origin" -H 'Content-Type: application/json' \
    -d '{"email": "heic@example.com", "username": "heic-test", "password": "correct-horse-battery-staple"}' \
    "$base/api/v1/auth/register")
[[ $code == 201 ]] || fail "register: HTTP $code $(cat "$work/register.json")"

code=$(curl -sS -o "$work/upload.json" -w '%{http_code}' -b "$work/jar" -H "Origin: $origin" \
    -F "file=@$photo;type=image/heic;filename=IMG_0001.HEIC" \
    "$base/api/v1/auth/me/picture")
[[ $code == 200 ]] || fail "upload: HTTP $code $(cat "$work/upload.json")"

for key in picture_url picture_small_url; do
    url=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' \
        "$work/upload.json" "$key")
    code=$(curl -sS -o "$work/$key" -D "$work/$key.headers" -w '%{http_code}' \
        -b "$work/jar" "$base$url")
    [[ $code == 200 ]] || fail "$key: HTTP $code"
    grep -qi '^content-type: image/webp' "$work/$key.headers" || fail "$key is not image/webp"
    python3 -c 'import sys; d = open(sys.argv[1], "rb").read(12)
sys.exit(not (d[:4] == b"RIFF" and d[8:] == b"WEBP"))' "$work/$key" ||
        fail "$key is not a WebP file"
    echo "$key: $(wc -c <"$work/$key") bytes of WebP"
done
grep -q SecretCam "$photo" || fail "the fixture lost its EXIF"
! grep -q SecretCam "$work/picture_url" || fail "the EXIF made it into the WebP"

step "Libraries and licences inside the running app"
docker exec "$name-backend" python -I /opt/image_check.py --pid 1

echo
echo "OK: the image decodes HEIC uploads to WebP and loads no GPL code."
