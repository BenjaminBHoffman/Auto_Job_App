"""Site accounts (FR-G8): one generated password per site, kept in the macOS Keychain.

Guarantees:
- Passwords are 20 characters from ``secrets``, with lower and upper case letters, digits, and symbols, and are
  stored under the service ``jobagent:<site>``; the IMAP password lives at ``jobagent:imap``.
- The Keychain is reached through ``keyring`` (the Security framework), so a password never appears in a process
  listing the way it would on a ``security`` command line. A store can be passed in for tests.
- Workday accounts are created only when the profile records ``consents.privacy_notice: true``.
- Nothing here logs or returns a password except to the caller that asked for it.
"""

from __future__ import annotations

import secrets
import string
from collections.abc import Mapping
from typing import Any, Protocol

from .forms import flatten

PREFIX = "jobagent:"
IMAP_SERVICE = "jobagent:imap"
SYMBOLS = "!#%+-.:=?@_"
LENGTH = 20


class AccountsError(RuntimeError):
    """The Keychain couldn't be used; the message says how to fix it."""


class Store(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...

    def set_password(self, service: str, username: str, password: str) -> None: ...


def generate_password(length: int = LENGTH) -> str:
    groups = (string.ascii_lowercase, string.ascii_uppercase, string.digits, SYMBOLS)
    alphabet = "".join(groups)
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(length))
        if all(any(char in group for char in password) for group in groups):
            return password


def may_create_workday_account(profile: Mapping[str, Any]) -> bool:
    return flatten(profile).get("consents.privacy_notice") is True


class Accounts:
    def __init__(self, store: Store | None = None) -> None:
        self._store = store

    def password(self, site: str, account: str, *, create: bool = False) -> str | None:
        """The saved password for ``account`` on ``site``; with ``create``, a new one is made and saved first."""
        service = PREFIX + site.lower()
        saved = self.store().get_password(service, account)
        if saved or not create:
            return saved
        made = generate_password()
        self.store().set_password(service, account, made)
        return made

    def imap_password(self, user: str) -> str | None:
        return self.store().get_password(IMAP_SERVICE, user)

    def store(self) -> Store:
        if self._store is None:
            try:
                import keyring
            except ImportError:
                raise AccountsError("The Keychain needs the keyring package: run `pip install keyring`.") from None
            self._store = keyring  # type: ignore[assignment]
        assert self._store is not None
        return self._store
