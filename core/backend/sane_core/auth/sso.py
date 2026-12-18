"""SSO — JWT issuance for Tier 1 Sane Apps.

The hub app is the identity provider for the satellite apps registered in
the Registry. When an operator logs into a satellite, that app redirects
through the hub; the hub verifies the operator's session, signs a
short-lived JWT with its RS256 private key, and hands the token back to
the satellite. The satellite validates the token against the hub's public
key (fetched once from ``/.well-known/sane-public-key``).

Key material lives on disk:
    settings.sso_private_key_path  (default: ./keys/sane_sso.pem)
    keys/sane_sso.pub.pem          (derived; generated alongside the private key)

In dev mode, :func:`ensure_keypair` auto-generates the keypair if missing.
In production, missing keys fail startup loudly — the operator must
provision them outside of git history.

Token claims:
    iss   issuer (the hub instance's base_url)
    sub   user id (UUID)
    email
    preferred_username   the user's username, once it is chosen (never a provisional one)
    aud   audience (satellite app id, if scoped)
    iat   issued-at
    exp   expires-at
    jti   one-time identifier for audit / revocation
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from sane_core.auth.models import User
from sane_core.config import get_settings

logger = logging.getLogger(__name__)

ALGORITHM = "RS256"
KEY_SIZE = 2048


# ---------------------------------------------------------------------------
# Key material
# ---------------------------------------------------------------------------


def _public_key_path(private_key_path: Path) -> Path:
    """Derive the public key path from the private key path."""
    return private_key_path.with_suffix(".pub.pem")


def _read_key_bytes(path: Path) -> bytes:
    return path.read_bytes()


def ensure_keypair() -> tuple[Path, Path]:
    """Return (private_path, public_path), generating the pair if missing.

    Generation only happens in non-production environments. In production,
    missing keys raise :class:`FileNotFoundError` so the operator sees an
    obvious failure rather than a quietly-generated key that doesn't match
    prior-issued tokens.
    """
    settings = get_settings()
    private_path = settings.sso_private_key_path
    public_path = _public_key_path(private_path)

    if private_path.exists() and public_path.exists():
        return private_path, public_path

    if settings.is_production:
        msg = (
            f"SSO keypair is missing at {private_path}. "
            "Generate it outside of git history and mount as a volume. "
            "See docs/SECURITY.md."
        )
        raise FileNotFoundError(msg)

    logger.warning(
        "sso.keypair_generating path=%s — dev/test only; do not run this flow in prod",
        private_path,
    )
    private_path.parent.mkdir(parents=True, exist_ok=True)

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_SIZE)
    private_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    private_path.write_bytes(private_bytes)
    public_path.write_bytes(public_bytes)
    private_path.chmod(0o600)
    public_path.chmod(0o644)

    return private_path, public_path


def read_public_key_pem() -> str:
    """Return the PEM-encoded public key string for the well-known endpoint."""
    _private_path, public_path = ensure_keypair()
    return _read_key_bytes(public_path).decode("utf-8")


# ---------------------------------------------------------------------------
# Token issuance + validation
# ---------------------------------------------------------------------------


def issue_token(
    user: User,
    *,
    issuer: str,
    audience: str | None = None,
    expires_in_minutes: int | None = None,
) -> str:
    """Mint a signed JWT for ``user``.

    ``issuer`` must be the hub's canonical public base URL (e.g.,
    https://hub.example.com). ``audience`` should be the satellite app id
    when scoped; None for a generic token that any hub-trusting app can
    accept.
    """
    settings = get_settings()
    private_path, _public_path = ensure_keypair()
    private_key = _read_key_bytes(private_path)

    now = datetime.now(UTC)
    exp_minutes = expires_in_minutes or settings.sso_token_expire_minutes

    payload: dict = {
        "iss": issuer,
        "sub": user.id,
        "email": user.email,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=exp_minutes)).timestamp()),
        "jti": secrets.token_hex(16),
    }
    if not user.username_provisional:
        # The username, so a satellite can show it rather than the email
        # (OIDC's standard claim name). A provisional one is left out: it
        # changes once the person chooses, so it can't name them in another
        # app's records.
        payload["preferred_username"] = user.username
    if audience is not None:
        payload["aud"] = audience

    token = jwt.encode(payload, private_key, algorithm=ALGORITHM)
    logger.info(
        "sso.token_issued sub=%s iss=%s aud=%s exp=%s jti=%s",
        user.id,
        issuer,
        audience,
        payload["exp"],
        payload["jti"],
    )
    return token


def validate_token(token: str, *, issuer: str, audience: str | None = None) -> dict:
    """Validate a JWT against the hub's public key. Returns the decoded claims.

    Use this only in tests or by satellite apps that want to validate
    without hitting the well-known endpoint each request. Production
    satellites cache the public key.
    """
    _private_path, public_path = ensure_keypair()
    public_key = _read_key_bytes(public_path)

    options = {}
    kwargs: dict = {"algorithms": [ALGORITHM], "issuer": issuer}
    if audience is not None:
        kwargs["audience"] = audience
    else:
        # No audience set at mint time → skip aud check
        options["verify_aud"] = False

    return jwt.decode(token, public_key, options=options, **kwargs)
