# SPDX-License-Identifier: Apache-2.0
"""oauth-connect — every way in and every outside account, on Authlib.

The built-in plugin that owns Google, Microsoft and Authentik sign-in (``oauth``) and
magic-link sign-in (``magic_link``), and connecting outside accounts
(``connect``), with the shared OAuth machinery in ``flows``. Password
sign-in stays in ``sane_core.auth``.

It ships inside the sane-core distribution so it is on by default: the
plugin host loads sane-core's own plugins without a pin, and every app
needs sign-in. ``SANE_PLUGINS_DISABLED=oauth-connect`` turns it off,
leaving password sign-in only. The plugin's notes live in
``plugins/oauth-connect/`` at the repository root.
"""
