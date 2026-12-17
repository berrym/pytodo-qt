"""kdf.py

Session key derivation using HKDF.
"""

from __future__ import annotations

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..core.logger import Logger

logger = Logger(__name__)


def derive_session_key(shared_secret: bytes, info: bytes, length: int = 32) -> bytes:
    """Derive a session key from a shared secret using HKDF.

    This is used to derive encryption keys from X25519 key exchange results.

    Args:
        shared_secret: Raw shared secret from key exchange
        info: Context info to bind the key to a specific purpose
        length: Desired key length in bytes (default 32 for AES-256)

    Returns:
        Derived key bytes
    """
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=None,  # Using info for domain separation instead
        info=info,
    )
    key = hkdf.derive(shared_secret)
    logger.log.debug("Derived session key using HKDF")
    return key


def derive_key_pair_from_session(shared_secret: bytes, session_id: bytes) -> tuple[bytes, bytes]:
    """Derive separate encryption and authentication keys from a session.

    Uses HKDF with different info strings to derive independent keys.

    Args:
        shared_secret: Raw shared secret from key exchange
        session_id: Unique session identifier

    Returns:
        Tuple of (encryption_key, auth_key), each 32 bytes
    """
    enc_key = derive_session_key(shared_secret, b"pytodo-encrypt-" + session_id, 32)
    auth_key = derive_session_key(shared_secret, b"pytodo-auth-" + session_id, 32)
    return enc_key, auth_key
