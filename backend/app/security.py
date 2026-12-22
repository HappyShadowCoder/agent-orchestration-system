import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings

_ENCRYPTED_PREFIX = "enc:v1:"
_KEY_FILE = Path(__file__).resolve().parents[2] / ".aos_key"


@lru_cache
def _get_fernet() -> Fernet:
    """Return a Fernet cipher backed by AOS_ENCRYPTION_KEY or a local 0600 `.aos_key` file."""
    env_key = (get_settings().aos_encryption_key or "").strip()
    if env_key:
        return Fernet(env_key.encode("utf-8"))

    if _KEY_FILE.exists():
        raw_key = _KEY_FILE.read_bytes().strip()
        return Fernet(raw_key)

    new_key = Fernet.generate_key()
    fd = os.open(str(_KEY_FILE), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, new_key)
    finally:
        os.close(fd)
    return Fernet(new_key)


def is_encrypted(value: str | None) -> bool:
    return bool(value and value.startswith(_ENCRYPTED_PREFIX))


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret string using Fernet before storing it in PostgreSQL."""
    if not plaintext:
        return ""
    if is_encrypted(plaintext):
        return plaintext
    token = _get_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")
    return f"{_ENCRYPTED_PREFIX}{token}"


def decrypt_secret(stored_value: str) -> str:
    """Decrypt a Fernet-encrypted secret from PostgreSQL.

    Transparently returns legacy plaintext values (without `enc:v1:` prefix) so
    existing local databases keep working until the secret is re-saved.
    """
    if not stored_value:
        return ""
    if not is_encrypted(stored_value):
        return stored_value
    ciphertext = stored_value[len(_ENCRYPTED_PREFIX) :]
    try:
        return _get_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        # Avoid crashing startup if key rotated; treat unreadable secret as unset
        return ""
