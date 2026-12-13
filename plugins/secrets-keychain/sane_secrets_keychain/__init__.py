"""Sane secrets provider ``keychain``: the OS keychain, through keyring.

Each key in ``.env.example`` is one entry in the signed-in user's keychain:
macOS Keychain, Windows Credential Locker, or the Secret Service on Linux
(GNOME Keyring, KWallet). The provider talks to it through the keyring library
(https://github.com/jaraco/keyring, MIT) and runs no other program.

An entry is a service and an account. By default the service is
``sane/<SECRETS_APP>/<APP_ENV>`` and the account is the key as written, so
SECRET_KEY for an app called demo, in dev, is account SECRET_KEY in service
sane/demo/dev. A template hint names another entry:

    AUTH_GOOGLE_ID=   # keychain: shared/google-oauth-id    (service shared)
    API_KEY=          # keychain: OTHER_NAME                 (same service)

The text after the last ``/`` is the account; anything before it is the
service. A key marked ``# optional`` is skipped when its entry is missing.

For laptops only: a server has no signed-in user with an unlocked keychain.
``check()`` says so when keyring finds no usable backend.

keyring is this provider's one dependency and is imported only inside its
methods, so the runner can load the module and say what's missing.
"""

from __future__ import annotations

__version__ = "0.1.0"

HINT = "keychain"
SERVICE_PREFIX = "sane"
MISSING_KEYRING = (
    "the keyring library isn't installed where the runner looks: reinstall this "
    "plugin with pip install --target .sane/secrets (keyring comes with it)"
)


def _keyring():
    """The keyring module, or None when it isn't installed."""
    try:
        import keyring
        import keyring.errors
    except ImportError:
        return None
    return keyring


def _label(backend) -> str:
    cls = type(backend)
    return f"{cls.__module__}.{cls.__qualname__}"


def _backend_problem(keyring) -> str | None:
    """Why keyring's chosen backend won't do, or None. Never touches a value."""
    from keyring.backends import chainer, fail, null

    try:
        backend = keyring.get_keyring()
    except Exception as exc:
        return f"keyring couldn't pick a backend ({exc.__class__.__name__})"
    chained = list(backend.backends) if isinstance(backend, chainer.ChainerBackend) else [backend]
    if isinstance(backend, (fail.Keyring, null.Keyring)) or not chained:
        return (
            f"no usable OS keychain (keyring chose {_label(backend)}); this provider is "
            "for a laptop with a signed-in, unlocked keychain, not a server"
        )
    for each in chained:
        if type(each).__module__.startswith("keyrings.alt"):
            return (
                f"keyring is using {_label(each)}, which keeps values in a file, not the OS "
                "keychain; uninstall keyrings.alt or set PYTHON_KEYRING_BACKEND"
            )
    return None


class KeychainProvider:
    name = "keychain"
    api = 1
    # The OS keeps entries encrypted in its own keychain; nothing in plain text.
    writes_to_disk = False

    # --- helpers ---------------------------------------------------------------------

    @staticmethod
    def default_service(settings) -> str:
        return f"{SERVICE_PREFIX}/{settings['SECRETS_APP']}/{settings['APP_ENV']}"

    def _split(self, text: str, settings) -> tuple[str, str]:
        service, _, account = text.rpartition("/")
        return (service or self.default_service(settings)), account

    def location(self, entry, settings) -> tuple[str, str]:
        """(service, account) for one template key."""
        hinted = entry.hint(HINT)
        if hinted:
            return self._split(hinted, settings)
        return self.default_service(settings), entry.key

    @staticmethod
    def _missing_settings(settings) -> list[str]:
        return [need for need in ("SECRETS_APP", "APP_ENV") if not settings.get(need)]

    def _missing_for(self, keys, settings) -> list[str]:
        """Settings the default service needs, if any key relies on it."""
        if all("/" in e.hint(HINT) for e in keys):
            return []
        return self._missing_settings(settings)

    def _ready(self, keys, settings):
        """The keyring module, or SystemExit with one secret-free line."""
        for need in self._missing_for(keys, settings):
            raise SystemExit(f"secrets: SECRETS_PROVIDER=keychain needs {need} in .env")
        keyring = _keyring()
        if keyring is None:
            raise SystemExit(f"secrets: {MISSING_KEYRING}")
        problem = _backend_problem(keyring)
        if problem:
            raise SystemExit(f"secrets: {problem}")
        return keyring

    @staticmethod
    def _read(keyring, service: str, account: str) -> str | None:
        """One value, in memory; SystemExit naming only the error's kind."""
        try:
            return keyring.get_password(service, account)
        except keyring.errors.KeyringError as exc:
            raise SystemExit(
                f"secrets: couldn't read the keychain ({exc.__class__.__name__}); is it unlocked?"
            ) from None

    # --- interface version 1 ---------------------------------------------------------

    def references(self, keys, settings):
        """Each key's keychain entry as keychain:<service>/<account>. Reads nothing."""
        if self._missing_for(keys, settings):
            return {e.key: "" for e in keys}
        return {e.key: "keychain:{}/{}".format(*self.location(e, settings)) for e in keys}

    def check(self, keys, settings):
        """keyring installed, a real OS keychain behind it, and every required entry there."""
        problems = [
            f"SECRETS_PROVIDER=keychain needs {need} in .env"
            for need in self._missing_for(keys, settings)
        ]
        if problems:
            return problems
        keyring = _keyring()
        if keyring is None:
            return [MISSING_KEYRING]
        problem = _backend_problem(keyring)
        if problem:
            return [problem]
        missing: dict[str, list[str]] = {}
        for e in keys:
            if e.optional:
                continue
            service, account = self.location(e, settings)
            try:
                found = keyring.get_password(service, account) is not None
            except keyring.errors.KeyringError as exc:
                return [f"couldn't read the keychain ({exc.__class__.__name__}); is it unlocked?"]
            if not found:
                missing.setdefault(service, []).append(account)
        return [
            f"not in the keychain (service {service}): {', '.join(accounts)}"
            for service, accounts in missing.items()
        ]

    def launch(self, keys, settings, command):
        keyring = self._ready(keys, settings)
        env: dict[str, str] = {}
        missing: list[str] = []
        for e in keys:
            service, account = self.location(e, settings)
            value = self._read(keyring, service, account)
            if value is not None:
                env[e.key] = value
            elif not e.optional:
                missing.append(f"{service}/{account}")
        if missing:
            raise SystemExit(
                f"secrets: not in the keychain: {', '.join(missing)} "
                "(scripts/with-secrets.sh --check)"
            )
        return env, list(command)

    def resolve(self, refs, settings):
        keyring = _keyring()
        if keyring is None:
            raise RuntimeError(MISSING_KEYRING)
        values = {}
        for key, ref in refs.items():
            if not ref.startswith("keychain:"):
                continue
            service, account = self._split(ref.removeprefix("keychain:"), settings)
            value = self._read(keyring, service, account)
            if value is not None:
                values[key] = value
        return values

    def store(self, name, value, settings):
        """Set one entry; the value stays in memory (no program is run).

        *name* is a key (account in the default service) or <service>/<account>.
        The keychain keeps one value per entry, so this replaces the old one.
        """
        keyring = _keyring()
        if keyring is None:
            raise RuntimeError(MISSING_KEYRING)
        if "/" not in name and self._missing_settings(settings):
            raise RuntimeError("SECRETS_APP and APP_ENV are needed to name the keychain entry")
        service, account = self._split(name, settings)
        try:
            keyring.set_password(service, account, value)
        except keyring.errors.KeyringError as exc:
            raise RuntimeError(
                f"couldn't store {account} in the keychain ({exc.__class__.__name__})"
            ) from None

    # No list(): keyring can't enumerate a keychain's entries.
    # No retire(): an entry has no versions; store() replaces the value in place,
    # so after cutover there's nothing old left to retire, and deleting the
    # entry would delete the value the app now uses.
