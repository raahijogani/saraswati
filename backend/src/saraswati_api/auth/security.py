"""Authentication security and cryptographic primitives for Saraswati.

This module provides bounded, hardened password hashing using Argon2id,
input validation, token generation, and constant-time verification.
All error messages are constant and redacted to avoid leaking sensitive data.
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import hmac
import re
import secrets
import threading
from typing import Generator

import argon2
from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import VerifyMismatchError


# Public constants for password policy
PASSWORD_MIN_LENGTH: int = 12
PASSWORD_MAX_LENGTH: int = 128
PASSWORD_MAX_UTF8_BYTES: int = 1024

# Argon2id policy parameters
ARGON2_TIME_COST: int = 3
ARGON2_MEMORY_COST: int = 65536
ARGON2_PARALLELISM: int = 1
ARGON2_SALT_LEN: int = 16
ARGON2_HASH_LEN: int = 32
ARGON2_VERSION: int = 19
ARGON2_TYPE: Type = Type.ID

# PHC string limit
MAX_PHC_LENGTH: int = 512

# Token constraints
TOKEN_MIN_LENGTH: int = 43
TOKEN_MAX_LENGTH: int = 128
TOKEN_ENTROPY_BYTES: int = 32
_TOKEN_PATTERN: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_-]+$")

# Base64 unpadded patterns for Argon2 PHC salt and digest
_SALT_B64_PATTERN: re.Pattern[str] = re.compile(r"^[A-Za-z0-9+/]{22}$")
_HASH_B64_PATTERN: re.Pattern[str] = re.compile(r"^[A-Za-z0-9+/]{43}$")

# Constant redacted error messages
AUTH_BUSY_MESSAGE: str = "Authentication busy"
AUTH_UNAVAILABLE_MESSAGE: str = "Authentication unavailable"
INVALID_PASSWORD_MESSAGE: str = "Invalid password"
INVALID_TOKEN_MESSAGE: str = "Invalid token"

# Precomputed valid public dummy PHC matching exact Argon2id parameters.
# Generated with cost m=65536, t=3, p=1, salt_len=16, hash_len=32, version=19.
# No hashing occurs at import time.
DUMMY_PASSWORD_HASH: str = (
    "$argon2id$v=19$m=65536,t=3,p=1$0hae8jxhKE+dSanjbuxaMA$IyjUKo90d25HikuiOVJ4K/s8EZuevKexg4goqL6KfAU"
)
DUMMY_CANDIDATE_PASSWORD: str = "ValidPassword123!"

# Concurrency bounding: process-local BoundedSemaphore(2) with 1.0s timeout
AUTH_SEMAPHORE: threading.BoundedSemaphore = threading.BoundedSemaphore(2)
AUTH_TIMEOUT_SECONDS: float = 1.0

# Argon2id password hasher instance configured with exact policy parameters
_hasher = PasswordHasher(
    time_cost=ARGON2_TIME_COST,
    memory_cost=ARGON2_MEMORY_COST,
    parallelism=ARGON2_PARALLELISM,
    hash_len=ARGON2_HASH_LEN,
    salt_len=ARGON2_SALT_LEN,
    type=ARGON2_TYPE,
)


class AuthSecurityError(ValueError):
    """Raised when authentication security policy validation fails.

    Always uses constant redacted error messages to prevent secret leakage.
    """


@contextmanager
def _auth_guard() -> Generator[None, None, None]:
    """Bound expensive Argon2 operations to 2 concurrent executions with a 1s timeout."""
    acquired = AUTH_SEMAPHORE.acquire(timeout=AUTH_TIMEOUT_SECONDS)
    if not acquired:
        raise AuthSecurityError(AUTH_BUSY_MESSAGE)
    try:
        yield
    finally:
        AUTH_SEMAPHORE.release()


def validate_password(password: str) -> str:
    """Validate candidate or creation password against security policy.

    Requires:
      - String type (non-strings rejected with typed constant error)
      - 12 <= Unicode character length <= 128
      - UTF-8 encoded byte length <= 1024
      - No NUL characters ('\\x00')
      - No surrogate code points (U+D800 to U+DFFF) or encoding errors

    Returns the EXACT unchanged value without trimming or normalization.
    """
    if not isinstance(password, str):
        raise AuthSecurityError(INVALID_PASSWORD_MESSAGE)

    if len(password) < PASSWORD_MIN_LENGTH or len(password) > PASSWORD_MAX_LENGTH:
        raise AuthSecurityError(INVALID_PASSWORD_MESSAGE)

    if "\x00" in password:
        raise AuthSecurityError(INVALID_PASSWORD_MESSAGE)

    # Reject surrogate code points which are invalid in UTF-8
    if any(0xD800 <= ord(c) <= 0xDFFF for c in password):
        raise AuthSecurityError(INVALID_PASSWORD_MESSAGE)

    try:
        utf8_bytes = password.encode("utf-8")
    except (UnicodeEncodeError, UnicodeError):
        raise AuthSecurityError(INVALID_PASSWORD_MESSAGE)

    if len(utf8_bytes) > PASSWORD_MAX_UTF8_BYTES:
        raise AuthSecurityError(INVALID_PASSWORD_MESSAGE)

    return password


def hash_password(password: str) -> str:
    """Hash a password using Argon2id with exact policy parameters and random salt.

    Validates password first, then executes hashing inside the concurrency guard.
    Catches backend exceptions and raises AuthSecurityError with constant safe message.
    """
    valid_password = validate_password(password)
    with _auth_guard():
        try:
            return _hasher.hash(valid_password)
        except Exception:
            raise AuthSecurityError(AUTH_UNAVAILABLE_MESSAGE) from None


def _is_valid_phc(password_hash: object) -> bool:
    """Validate that password_hash has canonical Argon2id PHC structure and exact policy parameters.

    Rejects hostile cost, invalid types, wrong versions, non-standard salt/hash lengths,
    and malformed or non-canonical base64 encodings BEFORE any costly argon2 operations are performed.
    """
    if not isinstance(password_hash, str):
        return False
    if len(password_hash) == 0 or len(password_hash) > MAX_PHC_LENGTH:
        return False
    if not password_hash.isascii():
        return False

    parts = password_hash.split("$")
    if len(parts) != 6 or parts[0] != "":
        return False
    if parts[1] != "argon2id":
        return False
    if parts[2] != f"v={ARGON2_VERSION}":
        return False
    if parts[3] != f"m={ARGON2_MEMORY_COST},t={ARGON2_TIME_COST},p={ARGON2_PARALLELISM}":
        return False

    salt_b64 = parts[4]
    hash_b64 = parts[5]

    if not _SALT_B64_PATTERN.fullmatch(salt_b64):
        return False
    if not _HASH_B64_PATTERN.fullmatch(hash_b64):
        return False

    try:
        params = extract_parameters(password_hash)
    except Exception:
        return False

    if not (
        params.type == ARGON2_TYPE
        and params.version == ARGON2_VERSION
        and params.time_cost == ARGON2_TIME_COST
        and params.memory_cost == ARGON2_MEMORY_COST
        and params.parallelism == ARGON2_PARALLELISM
        and params.salt_len == ARGON2_SALT_LEN
        and params.hash_len == ARGON2_HASH_LEN
    ):
        return False

    try:
        salt_bytes = base64.b64decode(salt_b64 + "==", validate=True)
        hash_bytes = base64.b64decode(hash_b64 + "=", validate=True)
    except Exception:
        return False

    if len(salt_bytes) != ARGON2_SALT_LEN or len(hash_bytes) != ARGON2_HASH_LEN:
        return False

    if base64.b64encode(salt_bytes).decode("ascii").rstrip("=") != salt_b64:
        return False
    if base64.b64encode(hash_bytes).decode("ascii").rstrip("=") != hash_b64:
        return False

    return True


def verify_password(password: str, password_hash: str | None) -> bool:
    """Verify candidate password against an Argon2id PHC string.

    Policy:
      - Candidate password policy matches creation policy; invalid passwords return False.
      - PHC strings > 512 chars or with parameters deviating from exact policy are rejected
        before Argon2 verification on the supplied hash.
      - Unknown (None) or malformed accounts verify against a precomputed dummy PHC with
        identical cost under the concurrency guard to reduce account-dependent timing signals,
        then ALWAYS return False (even if the dummy candidate matches).
      - Saturated concurrency raises AuthSecurityError('Authentication busy').
      - No raw passwords or hashes are included in errors or logs.
    """
    try:
        valid_password = validate_password(password)
    except AuthSecurityError:
        return False

    if password_hash != DUMMY_PASSWORD_HASH and _is_valid_phc(password_hash):
        with _auth_guard():
            try:
                assert isinstance(password_hash, str)
                return _hasher.verify(password_hash, valid_password)
            except VerifyMismatchError:
                return False
            except Exception:
                return False
    else:
        # Unknown, dummy, or malformed hash: perform dummy verification to avoid fastpath timing leak
        with _auth_guard():
            try:
                _hasher.verify(DUMMY_PASSWORD_HASH, valid_password)
            except Exception:
                pass
        return False


def generate_session_token() -> str:
    """Generate a high-entropy URL-safe session token.

    Uses secrets.token_urlsafe(32) which yields 43 URL-safe ASCII characters
    containing 256 bits of entropy.
    """
    token = secrets.token_urlsafe(TOKEN_ENTROPY_BYTES)
    assert len(token) == TOKEN_MIN_LENGTH
    return token


def session_token_digest(token: str) -> str:
    """Compute the SHA-256 digest of a session token for safe database lookup.

    Validates that the token consists of 43..128 URL-safe ASCII characters.
    Returns 64 lowercase hexadecimal ASCII characters.
    Raises AuthSecurityError('Invalid token') on any format mismatch without
    echoing the input token.
    """
    if not isinstance(token, str):
        raise AuthSecurityError(INVALID_TOKEN_MESSAGE)

    if len(token) < TOKEN_MIN_LENGTH or len(token) > TOKEN_MAX_LENGTH:
        raise AuthSecurityError(INVALID_TOKEN_MESSAGE)

    if not _TOKEN_PATTERN.fullmatch(token):
        raise AuthSecurityError(INVALID_TOKEN_MESSAGE)

    return hashlib.sha256(token.encode("ascii")).hexdigest()


def verify_bootstrap_token(candidate: str | None, configured: str | None) -> bool:
    """Verify a bootstrap token candidate against the configured value in constant time.

    Both values must be non-null and valid 43..128 URL-safe ASCII tokens.
    Returns False if either is missing, disabled, or malformed.
    Never echoes tokens in errors or logs.
    """
    if candidate is None or configured is None:
        return False

    if not isinstance(candidate, str) or not isinstance(configured, str):
        return False

    if len(candidate) < TOKEN_MIN_LENGTH or len(candidate) > TOKEN_MAX_LENGTH:
        return False

    if len(configured) < TOKEN_MIN_LENGTH or len(configured) > TOKEN_MAX_LENGTH:
        return False

    if not _TOKEN_PATTERN.fullmatch(candidate) or not _TOKEN_PATTERN.fullmatch(configured):
        return False

    return hmac.compare_digest(candidate, configured)


__all__ = [
    "AuthSecurityError",
    "PASSWORD_MIN_LENGTH",
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MAX_UTF8_BYTES",
    "ARGON2_TIME_COST",
    "ARGON2_MEMORY_COST",
    "ARGON2_PARALLELISM",
    "ARGON2_SALT_LEN",
    "ARGON2_HASH_LEN",
    "ARGON2_VERSION",
    "MAX_PHC_LENGTH",
    "TOKEN_MIN_LENGTH",
    "TOKEN_MAX_LENGTH",
    "TOKEN_ENTROPY_BYTES",
    "AUTH_BUSY_MESSAGE",
    "AUTH_UNAVAILABLE_MESSAGE",
    "INVALID_PASSWORD_MESSAGE",
    "INVALID_TOKEN_MESSAGE",
    "DUMMY_PASSWORD_HASH",
    "DUMMY_CANDIDATE_PASSWORD",
    "AUTH_SEMAPHORE",
    "AUTH_TIMEOUT_SECONDS",
    "validate_password",
    "hash_password",
    "verify_password",
    "generate_session_token",
    "session_token_digest",
    "verify_bootstrap_token",
]
