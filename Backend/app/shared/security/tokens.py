import hashlib
import secrets


def generate_refresh_token() -> str:
    """Opaque, high-entropy refresh token (sent to client, never stored raw)."""
    return secrets.token_urlsafe(48)


def hash_token(token: str) -> str:
    """SHA-256 is fine here: the token is random, not a user password."""
    return hashlib.sha256(token.encode()).hexdigest()
