"""Built-in plugins that ship with Sane core.

Currently: Design Agent, and oauth-connect (Google, Microsoft,
Authentik and magic-link sign-in), which is a built-in so it is on by default. The blog
target fulfillers extracted to sane-plugins in 0.5.0 (spec 003, Extraction
Wave 1) as ``sane-plugin-publish`` / ``sane-plugin-aggregate``.

Built-ins are discovered exactly like external plugins — through the
``sane.plugins`` entry-point group declared in backend/pyproject.toml —
and registered by ``sane_core.plugins.loader``. Importing this package has NO
side effects (the pre-002 import-time registration path is gone;
ADR_S0013 §1 forbids a second loader path).
"""
