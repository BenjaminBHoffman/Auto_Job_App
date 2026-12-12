"""Accounts the agent creates on ATS sites: one generated password per site, kept in your OS keychain
(macOS Keychain, Windows Credential Manager, or the Secret Service on Linux), never in a file."""
from __future__ import annotations

import secrets
import string

import keyring

SERVICE_PREFIX = "jobagent:"
IMAP_SERVICE = "jobagent:imap"


def password_for(site: str, email: str, create: bool = False) -> str | None:
    """The stored password for this site, or a new one when create=True."""
    service = SERVICE_PREFIX + site
    password = keyring.get_password(service, email)
    if password is None and create:
        password = _generate()
        keyring.set_password(service, email, password)
    return password


def has_account(site: str, email: str) -> bool:
    return keyring.get_password(SERVICE_PREFIX + site, email) is not None


def imap_password(user: str) -> str | None:
    return keyring.get_password(IMAP_SERVICE, user)


def _generate() -> str:
    """20 characters with every class most ATS password rules ask for."""
    alphabet = string.ascii_letters + string.digits
    core = [secrets.choice(alphabet) for _ in range(16)]
    return "".join(core) + secrets.choice(string.ascii_uppercase) + secrets.choice(string.ascii_lowercase) + \
        secrets.choice(string.digits) + secrets.choice("!@#$%*-_")
