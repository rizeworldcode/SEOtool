"""
Cryptographic module for LinkPilot Data Engine.
Provides AES-256-GCM encryption and decryption for sensitive credentials and tokens.
The master key is strictly retrieved from LINKPILOT_MASTER_KEY and validated against
known insecure defaults or weak values.
"""
import os
import base64
from typing import Optional
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes
from app.config.settings import settings

ENCRYPTED_PREFIX = "enc:v1:"

_KNOWN_INSECURE_KEYS = {
    "",
    "mock-master-key-must-be-changed-in-prod-32bytes!",
    "change-this-to-a-secure-32-byte-base64-key-in-production",
    "changeme",
    "secret",
    "default",
    "test-key",
}


class MasterKeyConfigurationError(ValueError):
    """Raised when LINKPILOT_MASTER_KEY is missing, weak, or uses a known insecure default."""


def get_configured_master_key() -> str:
    """Read LINKPILOT_MASTER_KEY from environment first, falling back to loaded settings."""
    env_val = os.environ.get("LINKPILOT_MASTER_KEY")
    if env_val is not None:
        return env_val.strip()
    return str(getattr(settings, "LINKPILOT_MASTER_KEY", "") or "").strip()


def validate_master_key(master_key: Optional[str] = None) -> str:
    """
    Validate that LINKPILOT_MASTER_KEY is present, sufficiently strong, and not a known default/mock key.
    Never logs or includes the key value in error messages.
    """
    key_val = get_configured_master_key() if master_key is None else str(master_key or "").strip()
    low = key_val.lower()
    if (
        not key_val
        or key_val in _KNOWN_INSECURE_KEYS
        or low in _KNOWN_INSECURE_KEYS
        or low.startswith("change-this")
        or low.startswith("mock-master-key")
        or len(key_val) < 16
    ):
        raise MasterKeyConfigurationError(
            "Invalid or insecure LINKPILOT_MASTER_KEY configuration. "
            "Set a strong random secret (>= 16 characters, e.g. 32-byte base64) in LINKPILOT_MASTER_KEY."
        )
    return key_val


def _derive_key(master_secret: str) -> bytes:
    """Derive a fixed 256-bit key from the master secret using HKDF-SHA256."""
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"linkpilot-salt-v1",
        info=b"credential-encryption",
    )
    return hkdf.derive(master_secret.encode("utf-8"))


def encrypt_secret(plaintext: str) -> str:
    """
    Encrypt plaintext string using AES-256-GCM.
    Returns base64-encoded string: nonce (12 bytes) + ciphertext + tag.
    """
    master_key = validate_master_key()
    key = _derive_key(master_key)
    aesgcm = AESGCM(key)
    nonce = os.urandom(12)
    ciphertext = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.b64encode(nonce + ciphertext).decode("utf-8")


def decrypt_secret(encrypted_b64: str) -> str:
    """
    Decrypt base64-encoded string using AES-256-GCM.
    Extracts nonce (first 12 bytes) and decrypts payload.
    """
    master_key = validate_master_key()
    key = _derive_key(master_key)
    aesgcm = AESGCM(key)
    data = base64.b64decode(encrypted_b64.encode("utf-8"))
    nonce = data[:12]
    ciphertext = data[12:]
    decrypted_bytes = aesgcm.decrypt(nonce, ciphertext, None)
    return decrypted_bytes.decode("utf-8")


def encrypt_vault_value(plaintext: str) -> str:
    """Encrypt a secret and wrap it with the explicit `enc:v1:` envelope prefix."""
    if not plaintext:
        return ""
    if plaintext.startswith(ENCRYPTED_PREFIX):
        # Already encrypted; verify it can be decrypted with the active key before returning.
        decrypt_vault_value(plaintext)
        return plaintext
    return f"{ENCRYPTED_PREFIX}{encrypt_secret(plaintext)}"


def decrypt_vault_value(stored_value: str) -> str:
    """Decrypt an `enc:v1:`-prefixed secret (or raw base64 AES-GCM payload)."""
    if not stored_value:
        return ""
    payload = stored_value[len(ENCRYPTED_PREFIX):] if stored_value.startswith(ENCRYPTED_PREFIX) else stored_value
    return decrypt_secret(payload)
