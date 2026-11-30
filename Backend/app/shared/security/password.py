from pwdlib import PasswordHash

# Argon2id with library-recommended parameters
_hasher = PasswordHash.recommended()

# Used when a user is not found, so the response time is the same
# whether or not the account exists (prevents user enumeration).
_DUMMY_HASH = _hasher.hash("dummy-password-for-timing-safety")


def hash_password(plain: str) -> str:
    return _hasher.hash(plain)


def verify_password(plain: str, hashed: str) -> tuple[bool, str | None]:
    """Returns (is_valid, new_hash_if_rehash_needed)."""
    return _hasher.verify_and_update(plain, hashed)


def fake_verify() -> None:
    _hasher.verify("not-the-password", _DUMMY_HASH)
