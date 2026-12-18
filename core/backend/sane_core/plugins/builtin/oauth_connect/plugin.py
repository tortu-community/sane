# SPDX-License-Identifier: Apache-2.0
"""The oauth-connect plugin class, registered through sane-core's entry points."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from sane_core.config import Settings
from sane_core.connections.models import ConnectionType
from sane_core.plugins.base import BasePlugin, Maturity, Modality, TargetDescriptor
from sane_core.plugins.builtin.oauth_connect.router import router as _router

if TYPE_CHECKING:
    from fastapi import APIRouter


class OAuthConnectPlugin(BasePlugin):
    """Sign-in with Google, Microsoft, Authentik and magic link (on by default), and
    connecting outside accounts into the Connections store."""

    id: ClassVar[str] = "oauth-connect"
    name: ClassVar[str] = "OAuth Connect"
    version: ClassVar[str] = "0.1.0"
    description: ClassVar[str] = (
        "Google, Microsoft, Authentik and magic-link sign-in, and connecting outside "
        "accounts, on Authlib. Ships on by default."
    )
    capabilities: ClassVar[list[str]] = ["sign-in", "connect-accounts"]
    targets: ClassVar[list[TargetDescriptor]] = [
        TargetDescriptor(
            id="google",
            label="Google",
            value_prop="Connect a Google account so apps can use its APIs for you.",
            modality=Modality.CLOUD,
            connection_types=[ConnectionType.GOOGLE_OAUTH],
            maturity=Maturity.REAL,
        ),
    ]
    api_router: ClassVar[APIRouter | None] = _router
    # Same URLs core served before the move: /api/v1/auth/...
    api_prefix: ClassVar[str] = "/auth"

    async def initialize(self) -> None:
        return None

    @classmethod
    def sign_in_methods(cls, settings: Settings) -> tuple[bool, list[str]]:
        """Return ``(magic_link, oauth_providers)`` for ``GET /auth/providers``.

        A method is listed only when its flag is on and its credentials are
        set; disabled providers are absent, not present with ``false``.
        """
        oauth: list[str] = []
        if settings.google_effectively_enabled:
            oauth.append("google")
        if settings.microsoft_effectively_enabled:
            oauth.append("microsoft")
        if settings.authentik_effectively_enabled:
            oauth.append("authentik")
        return settings.magic_link_effectively_enabled, oauth
