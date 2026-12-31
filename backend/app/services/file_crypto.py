"""Per-file AES-256-GCM for file bytes kept outside the database.

Object layout: ``b"MBF1" + nonce (12 bytes, random per encryption) + ciphertext + 16-byte tag``. The key id is kept in
the file's stored_files row, not in the object, so a rotation only needs the old key to stay readable
(FILE_ENCRYPTION_PREVIOUS_KEYS). The associated data names the hospital and the object key, so an object copied
over another file's key, or another hospital's, fails authentication instead of being served.

Limit: a random 96-bit nonce under one master key is safe for far more files than one hospital will hold
(NIST's bound is 2**32 messages per key); rotate the key well before that.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"MBF1"
NONCE_BYTES = 12


class StorageError(RuntimeError):
    """A stored file could not be read or written safely. The message never carries file content, keys or secrets."""


def _decode_key(text: str) -> bytes | None:
    try:
        raw = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == 32 else None


def load_key_set(current_text: str, current_id: str, previous_text: str, env_name: str) -> tuple[str, dict[str, bytes]]:
    """(current key id, every readable key by id) for one master key kept in the environment as ``env_name`` (base64
    of 32 bytes), with ``{env_name}_ID`` and old keys in ``{env_name_prefix}_PREVIOUS_KEYS`` ("id:base64,...").
    Raises StorageError, naming the variables but never a value, when the configuration is unusable."""
    previous_name = env_name.removesuffix("_KEY") + "_PREVIOUS_KEYS"
    keys: dict[str, bytes] = {}
    for entry in filter(None, (p.strip() for p in previous_text.split(","))):
        key_id, _, text = entry.partition(":")
        key = _decode_key(text)
        if not key_id or key is None:
            raise StorageError(f"{previous_name} is not 'id:base64key' (32-byte keys) entries")
        keys[key_id] = key
    current = _decode_key(current_text)
    if not current_id or current is None:
        raise StorageError(f"{env_name} must be set to base64 of 32 random bytes")
    keys[current_id] = current
    return current_id, keys


def load_keys(config) -> tuple[str, dict[str, bytes]]:
    """(current key id, every readable key by id). Raises StorageError when the configuration is unusable."""
    return load_key_set(config.file_encryption_key, config.file_encryption_key_id,
                        config.file_encryption_previous_keys, "FILE_ENCRYPTION_KEY")


def key_problems(current_text: str, current_id: str, previous_text: str, env_name: str) -> list[str]:
    """Startup problems for one master key (names only, never values)."""
    try:
        load_key_set(current_text, current_id, previous_text, env_name)
    except StorageError as exc:
        return [str(exc)]
    return []


def config_problems(config) -> list[str]:
    """Startup problems for an object-storage backend (names only, never values)."""
    return key_problems(config.file_encryption_key, config.file_encryption_key_id,
                        config.file_encryption_previous_keys, "FILE_ENCRYPTION_KEY")


def generate_key() -> str:
    """A new master key, base64. For the operator to put in the environment; the app never stores it."""
    return base64.b64encode(os.urandom(32)).decode()


def _aad(tenant_id: str, object_key: str) -> bytes:
    return f"{tenant_id}\n{object_key}".encode()


def encrypt(config, tenant_id: str, object_key: str, plain: bytes) -> tuple[bytes, str]:
    """(object bytes, key id used)."""
    key_id, keys = load_keys(config)
    nonce = os.urandom(NONCE_BYTES)  # fresh for every encryption, including a retry of the same file
    return MAGIC + nonce + AESGCM(keys[key_id]).encrypt(nonce, plain, _aad(tenant_id, object_key)), key_id


def decrypt(config, tenant_id: str, object_key: str, key_id: str | None, blob: bytes) -> bytes:
    """The plain bytes, or StorageError if the key is unknown or the object was altered or belongs elsewhere."""
    _, keys = load_keys(config)
    key = keys.get(key_id or "")
    if key is None:
        raise StorageError("The stored file was encrypted with a key that is not configured")
    if len(blob) < len(MAGIC) + NONCE_BYTES + 16 or not blob.startswith(MAGIC):
        raise StorageError("The stored file is not in the expected format")
    nonce = blob[len(MAGIC):len(MAGIC) + NONCE_BYTES]
    try:
        return AESGCM(key).decrypt(nonce, blob[len(MAGIC) + NONCE_BYTES:], _aad(tenant_id, object_key))
    except InvalidTag:
        raise StorageError("The stored file failed its authentication check") from None
