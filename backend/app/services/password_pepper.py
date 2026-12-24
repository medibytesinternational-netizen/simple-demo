"""Password pepper (Phase 4, task 2): the stored Argon2id hash is encrypted with a key kept outside the database, so
a stolen copy of the database alone cannot be attacked offline.

Design: encrypt the hash, not HMAC the password. ``pep1$<key id>$<base64url(nonce || AES-256-GCM(argon2 hash))>``,
authenticated with the hospital and the account id, so a sealed hash cannot be moved to another account. Chosen
because it is reversible with the key and upgradable without the password:

* switching it on seals every existing hash at once (``python -m app.password_pepper seal``), no reset, no sign-in;
* rotation re-seals under the new key id with the old key still configured (``seal`` again);
* recovery: ``unseal`` turns every hash back into plain Argon2id while the key exists, the way back if the key
  store must be abandoned. Argon2id stays the real password protection underneath, as before.

Key loss is the risk: without the key, no sealed password can be checked, and every person needs an Admin reset
code (services/password_reset.py, which works without the old password). Back the key up as the MFA key is.

Off while PASSWORD_PEPPER_KEY is unset: hashes are stored and read exactly as before. A sealed hash whose key is not
configured, or that fails its check, never matches (fail closed), at the same cost as a wrong password. Keys are
never logged or returned. Keys come from a KeyProvider; the environment one (base64 of 32 bytes, key id, previous
keys "id:base64", as MFA_ENCRYPTION_KEY) is the interim provider until a KMS is chosen; a KMS provider implements the
same two methods and is installed with set_provider().
"""

from __future__ import annotations

import base64
import os
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..config import settings
from . import file_crypto

PREFIX = "pep1$"


class KeyProvider(Protocol):
    def current(self) -> tuple[str, bytes]:
        """(key id, 32-byte key) to seal with. Raises file_crypto.StorageError when unusable."""

    def get(self, key_id: str) -> bytes | None:
        """The key with this id, or None when it is not configured."""


class EnvironmentKeys:
    """PASSWORD_PEPPER_KEY, PASSWORD_PEPPER_KEY_ID and PASSWORD_PEPPER_PREVIOUS_KEYS."""

    def _load(self) -> tuple[str, dict[str, bytes]]:
        return file_crypto.load_key_set(settings.password_pepper_key, settings.password_pepper_key_id,
                                        settings.password_pepper_previous_keys, "PASSWORD_PEPPER_KEY")

    def current(self) -> tuple[str, bytes]:
        key_id, keys = self._load()
        return key_id, keys[key_id]

    def get(self, key_id: str) -> bytes | None:
        try:
            return self._load()[1].get(key_id)
        except file_crypto.StorageError:
            return None


_provider: KeyProvider = EnvironmentKeys()


def set_provider(provider: KeyProvider) -> None:
    """Install another key source (a KMS client) in place of the environment."""
    global _provider
    _provider = provider


def enabled() -> bool:
    """On with PASSWORD_PEPPER_KEY set, or with another provider installed (a KMS)."""
    return bool(settings.password_pepper_key) or not isinstance(_provider, EnvironmentKeys)


def is_sealed(stored: str | None) -> bool:
    return bool(stored) and stored.startswith(PREFIX)


def _aad(user_id: str) -> bytes:
    return f"{settings.tenant_id}\npassword-hash\n{user_id}".encode()


def seal(user_id: str, argon2_hash: str) -> str:
    """What to store for this hash: sealed under the current key while the pepper is on, else unchanged."""
    if not enabled():
        return argon2_hash
    key_id, key = _provider.current()
    nonce = os.urandom(12)
    blob = nonce + AESGCM(key).encrypt(nonce, argon2_hash.encode(), _aad(user_id))
    return f"{PREFIX}{key_id}${base64.urlsafe_b64encode(blob).decode().rstrip('=')}"


def unseal(user_id: str, stored: str) -> str | None:
    """The Argon2id hash in a stored value, or None when it is sealed and cannot be opened (fail closed)."""
    if not is_sealed(stored):
        return stored
    key_id, _, text = stored[len(PREFIX):].partition("$")
    key = _provider.get(key_id)
    if key is None or not text:
        return None
    try:
        blob = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        return AESGCM(key).decrypt(blob[:12], blob[12:], _aad(user_id)).decode()
    except (InvalidTag, ValueError):
        return None


def needs_reseal(stored: str) -> bool:
    """True when the pepper is on and this value is plain or sealed under an older key."""
    if not enabled():
        return False
    if not is_sealed(stored):
        return True
    try:
        return stored[len(PREFIX):].partition("$")[0] != _provider.current()[0]
    except file_crypto.StorageError:
        return False


def config_problems(config) -> list[str]:
    """Startup problems (names only, never values)."""
    problems = []
    if config.password_pepper_key:
        problems += file_crypto.key_problems(config.password_pepper_key, config.password_pepper_key_id,
                                             config.password_pepper_previous_keys, "PASSWORD_PEPPER_KEY")
    elif config.password_pepper_required:
        problems.append("PASSWORD_PEPPER_REQUIRED is set but PASSWORD_PEPPER_KEY is not")
    return problems
