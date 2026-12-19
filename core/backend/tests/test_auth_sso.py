"""Unit tests for sane_core.auth.sso — key generation + JWT issue/validate round-trip."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import AsyncClient

from sane_core.auth import sso
from sane_core.auth.service import create_user
from sane_core.config import get_settings


@pytest.fixture
def _keys_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point SSO key generation at a throwaway dir for each test."""
    key_path = tmp_path / "keys" / "sane_sso.pem"
    monkeypatch.setenv("SSO_PRIVATE_KEY_PATH", str(key_path))
    get_settings.cache_clear()
    yield key_path
    get_settings.cache_clear()


async def _make_user(db_session):
    user = await create_user(db_session, email="sso@example.com", password="password123!")
    await db_session.commit()
    return user


# ---------------------------------------------------------------------------
# Key generation
# ---------------------------------------------------------------------------


def test_ensure_keypair_generates_missing_keys_in_dev(_keys_dir: Path) -> None:
    priv, pub = sso.ensure_keypair()
    assert priv.exists()
    assert pub.exists()
    assert priv.read_bytes().startswith(b"-----BEGIN PRIVATE KEY-----")
    assert pub.read_bytes().startswith(b"-----BEGIN PUBLIC KEY-----")


def test_ensure_keypair_idempotent(_keys_dir: Path) -> None:
    priv1, pub1 = sso.ensure_keypair()
    mtime_priv = priv1.stat().st_mtime_ns
    mtime_pub = pub1.stat().st_mtime_ns

    priv2, pub2 = sso.ensure_keypair()
    assert priv2 == priv1
    assert pub2 == pub1
    # Same files — not regenerated
    assert priv2.stat().st_mtime_ns == mtime_priv
    assert pub2.stat().st_mtime_ns == mtime_pub


@pytest.mark.asvs("V9.1.3")
def test_ensure_keypair_fails_loudly_in_production(
    _keys_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://sane.example")
    get_settings.cache_clear()

    with pytest.raises(FileNotFoundError, match="SSO keypair is missing"):
        sso.ensure_keypair()


# ---------------------------------------------------------------------------
# Token issuance + validation
# ---------------------------------------------------------------------------


async def test_issue_and_validate_token_round_trip(_keys_dir: Path, db_session) -> None:
    user = await _make_user(db_session)
    token = sso.issue_token(user, issuer="https://sane.test")
    claims = sso.validate_token(token, issuer="https://sane.test")
    assert claims["sub"] == user.id
    assert claims["email"] == user.email
    assert claims["iss"] == "https://sane.test"
    assert "jti" in claims
    assert "exp" in claims
    assert "iat" in claims


async def test_token_carries_the_username_once_it_is_chosen(_keys_dir: Path, db_session) -> None:
    user = await _make_user(db_session)
    assert user.username_provisional is True
    claims = sso.validate_token(
        sso.issue_token(user, issuer="https://sane.test"), issuer="https://sane.test"
    )
    assert "preferred_username" not in claims  # a provisional name names no one

    user.username = "doug"
    user.username_provisional = False
    claims = sso.validate_token(
        sso.issue_token(user, issuer="https://sane.test"), issuer="https://sane.test"
    )
    assert claims["preferred_username"] == "doug"
    assert claims["email"] == user.email


async def test_token_with_audience_requires_matching_aud(_keys_dir: Path, db_session) -> None:
    user = await _make_user(db_session)
    token = sso.issue_token(user, issuer="https://sane.test", audience="open-parcels")

    # Correct audience validates
    claims = sso.validate_token(token, issuer="https://sane.test", audience="open-parcels")
    assert claims["aud"] == "open-parcels"

    # Different audience fails
    with pytest.raises(jwt.InvalidAudienceError):
        sso.validate_token(token, issuer="https://sane.test", audience="other-app")


async def test_token_invalid_issuer_rejected(_keys_dir: Path, db_session) -> None:
    user = await _make_user(db_session)
    token = sso.issue_token(user, issuer="https://sane.test")
    with pytest.raises(jwt.InvalidIssuerError):
        sso.validate_token(token, issuer="https://different-sane.test")


@pytest.mark.asvs("V9.2.1")
async def test_expired_token_rejected(_keys_dir: Path, db_session) -> None:
    user = await _make_user(db_session)
    # Issue a token already in the past — -1 minute puts exp well before now.
    token = sso.issue_token(user, issuer="https://sane.test", expires_in_minutes=-1)
    with pytest.raises(jwt.ExpiredSignatureError):
        sso.validate_token(token, issuer="https://sane.test")


@pytest.mark.asvs("V9.1.1")
async def test_token_forged_signature_rejected(_keys_dir: Path, db_session) -> None:
    """A token signed with a different key must fail validation against Sane's public key."""
    user = await _make_user(db_session)
    # Generate an unrelated RSA key and forge a token
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_pem = other_key.private_bytes(
        encoding=ser.Encoding.PEM,
        format=ser.PrivateFormat.PKCS8,
        encryption_algorithm=ser.NoEncryption(),
    )
    forged = jwt.encode(
        {
            "iss": "https://sane.test",
            "sub": user.id,
            "email": user.email,
            "exp": int((datetime.now(UTC) + timedelta(minutes=15)).timestamp()),
            "iat": int(datetime.now(UTC).timestamp()),
        },
        other_pem,
        algorithm="RS256",
    )

    with pytest.raises(jwt.InvalidSignatureError):
        sso.validate_token(forged, issuer="https://sane.test")


def test_read_public_key_pem_returns_pem_string(_keys_dir: Path) -> None:
    pem = sso.read_public_key_pem()
    assert "BEGIN PUBLIC KEY" in pem
    assert "END PUBLIC KEY" in pem


# ---------------------------------------------------------------------------
# /.well-known endpoints
# ---------------------------------------------------------------------------


@pytest.mark.asvs("V4.1.1")
async def test_public_key_endpoint_serves_pem(client: AsyncClient, _keys_dir: Path) -> None:
    response = await client.get("/.well-known/sane-public-key")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-pem-file")
    assert "BEGIN PUBLIC KEY" in response.text
    assert "max-age=3600" in response.headers.get("cache-control", "")


async def test_manifest_endpoint_returns_contract_shape(
    client: AsyncClient, _keys_dir: Path
) -> None:
    response = await client.get("/.well-known/sane-manifest.json")
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == "sane-core"
    assert body["type"] == "sane-core"
    assert body["name"] == "Sane"
    assert "version" in body
    assert "auth" in body
    assert body["auth"]["type"] == "sane-sso"
    assert "public_key_endpoint" in body["auth"]
    assert body["auth"]["public_key_endpoint"].endswith("/.well-known/sane-public-key")
    # Capability list shape
    assert isinstance(body["capabilities"], list)
    assert "auth" in body["capabilities"]
    assert "sso-issuer" in body["capabilities"]


async def test_public_key_and_manifest_are_unauthenticated(
    client: AsyncClient, _keys_dir: Path
) -> None:
    """Well-known endpoints MUST be reachable without a session cookie."""
    client.cookies.clear()
    pk_resp = await client.get("/.well-known/sane-public-key")
    manifest_resp = await client.get("/.well-known/sane-manifest.json")
    assert pk_resp.status_code == 200
    assert manifest_resp.status_code == 200
