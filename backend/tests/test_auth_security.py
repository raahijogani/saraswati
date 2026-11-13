"""Unit tests for authentication security, Argon2id hashing, and tokens.

Tests enforce:
- Exact Argon2id parameters (m=65536, t=3, p=1, salt=16, hash=32, v=19)
- Random salt generation per hash
- Strict password policy (12..128 chars, <=1024 UTF-8 bytes, no NUL/surrogates, no trim)
- Good, bad, unknown, dummy, and corrupt password verification
- Hostile PHC costs rejected BEFORE argon2 verify call
- Bounded 2-slot concurrency with 1s timeout and leak-free release on success/error
- URL-safe tokens (43..128 chars), SHA-256 digests, and constant-time bootstrap check
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from argon2 import Type, extract_parameters
from argon2.exceptions import VerificationError

from saraswati_api.auth.security import (
    ARGON2_HASH_LEN,
    ARGON2_MEMORY_COST,
    ARGON2_PARALLELISM,
    ARGON2_SALT_LEN,
    ARGON2_TIME_COST,
    ARGON2_TYPE,
    ARGON2_VERSION,
    AUTH_BUSY_MESSAGE,
    AUTH_SEMAPHORE,
    AUTH_UNAVAILABLE_MESSAGE,
    DUMMY_CANDIDATE_PASSWORD,
    DUMMY_PASSWORD_HASH,
    INVALID_PASSWORD_MESSAGE,
    INVALID_TOKEN_MESSAGE,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MAX_UTF8_BYTES,
    PASSWORD_MIN_LENGTH,
    TOKEN_MAX_LENGTH,
    TOKEN_MIN_LENGTH,
    AuthSecurityError,
    _hasher,
    generate_session_token,
    hash_password,
    session_token_digest,
    validate_password,
    verify_bootstrap_token,
    verify_password,
)


# --- 1. Password Policy and Validation Tests ---

def test_validate_password_valid_exact_boundaries():
    min_pw = "A" * PASSWORD_MIN_LENGTH
    assert validate_password(min_pw) == min_pw

    max_pw = "B" * PASSWORD_MAX_LENGTH
    assert validate_password(max_pw) == max_pw

    normal_pw = "CorrectHorseBatteryStaple123!"
    assert validate_password(normal_pw) == normal_pw


def test_validate_password_preserves_exact_value_no_trim_or_normalization():
    padded_pw = "  P@ssword123456  "
    assert validate_password(padded_pw) == padded_pw
    assert len(validate_password(padded_pw)) == len(padded_pw)

    # Decomposed Unicode (e + combining acute accent) remains unnormalized
    decomposed = "cafe\u030112345678"
    assert validate_password(decomposed) == decomposed
    assert decomposed != "café12345678"  # Remains in its exact codepoint sequence


def test_validate_password_rejects_non_strings():
    for bad_input in [None, 123456789012, b"A" * 16, ["A" * 16], {"pw": "A" * 16}]:
        with pytest.raises(AuthSecurityError) as exc_info:
            validate_password(bad_input)  # type: ignore
        assert str(exc_info.value) == INVALID_PASSWORD_MESSAGE


def test_validate_password_rejects_invalid_lengths():
    too_short = "Short123!"
    with pytest.raises(AuthSecurityError) as exc_short:
        validate_password(too_short)
    assert str(exc_short.value) == INVALID_PASSWORD_MESSAGE

    too_long = "C" * (PASSWORD_MAX_LENGTH + 1)
    with pytest.raises(AuthSecurityError) as exc_long:
        validate_password(too_long)
    assert str(exc_long.value) == INVALID_PASSWORD_MESSAGE


def test_validate_password_rejects_nul_byte():
    pw_with_nul = "ValidPassword\x00123"
    with pytest.raises(AuthSecurityError) as exc_info:
        validate_password(pw_with_nul)
    assert str(exc_info.value) == INVALID_PASSWORD_MESSAGE


def test_validate_password_rejects_surrogates_and_invalid_unicode():
    surrogate_pw = "ValidPasswd\ud800123"
    with pytest.raises(AuthSecurityError) as exc_info:
        validate_password(surrogate_pw)
    assert str(exc_info.value) == INVALID_PASSWORD_MESSAGE

    # Ensure raw password/secret is never echoed in exception
    assert "\ud800" not in repr(exc_info.value)
    assert "ValidPasswd" not in repr(exc_info.value)


# --- 2. Argon2id Hashing and Parameter Enforcement ---

def test_hash_password_exact_policy_parameters_and_distinct_salts():
    pw = "SuperSecretPassword123!"
    h1 = hash_password(pw)
    h2 = hash_password(pw)

    # Distinct random salts per hash
    assert h1 != h2
    assert len(h1) <= 512
    assert len(h2) <= 512

    # Verify extracted parameters match policy exactly
    params = extract_parameters(h1)
    assert params.type == ARGON2_TYPE == Type.ID
    assert params.version == ARGON2_VERSION == 19
    assert params.time_cost == ARGON2_TIME_COST == 3
    assert params.memory_cost == ARGON2_MEMORY_COST == 65536
    assert params.parallelism == ARGON2_PARALLELISM == 1
    assert params.salt_len == ARGON2_SALT_LEN == 16
    assert params.hash_len == ARGON2_HASH_LEN == 32


def test_hash_password_rejects_invalid_password_before_argon():
    with pytest.raises(AuthSecurityError) as exc_info:
        hash_password("short")
    assert str(exc_info.value) == INVALID_PASSWORD_MESSAGE


# --- 3. Password Verification Tests ---

def test_verify_password_good_and_bad_and_unknown():
    pw = "SecureCandidatePassword123!"
    pw_hash = hash_password(pw)

    # Valid password against valid hash
    assert verify_password(pw, pw_hash) is True

    # Bad password against valid hash
    assert verify_password("WrongPassword123!", pw_hash) is False

    # Valid password against unknown account (None)
    assert verify_password(pw, None) is False

    # Invalid password against valid hash returns False immediately
    assert verify_password("short", pw_hash) is False
    assert verify_password(None, pw_hash) is False  # type: ignore


def test_verify_password_dummy_hash_behavior():
    # Unknown account with dummy candidate password returns False
    assert verify_password(DUMMY_CANDIDATE_PASSWORD, None) is False

    # Direct verification against DUMMY_PASSWORD_HASH always returns False
    # even when the candidate matches the dummy hash creation secret
    assert verify_password(DUMMY_CANDIDATE_PASSWORD, DUMMY_PASSWORD_HASH) is False
    assert verify_password("OtherPassword123!", DUMMY_PASSWORD_HASH) is False


def test_verify_password_corrupt_and_malformed_hashes():
    pw = "SecureCandidatePassword123!"

    corrupt_hashes = [
        "",
        "not_a_valid_phc_string",
        "$argon2id$",
        "$argon2id$v=19$m=65536,t=3,p=1$short",
        "$argon2id$v=19$m=65536,t=3,p=1$invalid_salt$invalid_hash",
        "$argon2id$" + "a" * 513,  # exceeds 512 chars
        12345,  # non-string
    ]
    for ch in corrupt_hashes:
        assert verify_password(pw, ch) is False  # type: ignore


def test_verify_password_blocks_hostile_cost_before_argon():
    pw = "SecureCandidatePassword123!"

    hostile_hashes = [
        # Hostile memory (1 GiB)
        "$argon2id$v=19$m=1048576,t=3,p=1$0hae8jxhKE+dSanjbuxaMA$IyjUKo90d25HikuiOVJ4K/s8EZuevKexg4goqL6KfAU",
        # Hostile time
        "$argon2id$v=19$m=65536,t=100,p=1$0hae8jxhKE+dSanjbuxaMA$IyjUKo90d25HikuiOVJ4K/s8EZuevKexg4goqL6KfAU",
        # Hostile parallelism
        "$argon2id$v=19$m=65536,t=3,p=4$0hae8jxhKE+dSanjbuxaMA$IyjUKo90d25HikuiOVJ4K/s8EZuevKexg4goqL6KfAU",
        # Wrong type (Argon2i instead of Argon2id)
        "$argon2i$v=19$m=65536,t=3,p=1$0hae8jxhKE+dSanjbuxaMA$IyjUKo90d25HikuiOVJ4K/s8EZuevKexg4goqL6KfAU",
        # Wrong version (v=16 instead of v=19)
        "$argon2id$v=16$m=65536,t=3,p=1$0hae8jxhKE+dSanjbuxaMA$IyjUKo90d25HikuiOVJ4K/s8EZuevKexg4goqL6KfAU",
    ]

    mock_hasher = MagicMock()
    mock_hasher.verify.side_effect = _hasher.verify
    with patch("saraswati_api.auth.security._hasher", mock_hasher):
        for hh in hostile_hashes:
            result = verify_password(pw, hh)
            assert result is False

        # Verify that _hasher.verify was NEVER called with any hostile hash
        for call_args in mock_hasher.verify.call_args_list:
            called_hash = call_args[0][0]
            assert called_hash == DUMMY_PASSWORD_HASH
            for hh in hostile_hashes:
                assert called_hash != hh


# --- 4. Concurrency Bounding and Timeout Tests ---

def test_concurrency_bounding_two_slots_and_busy_error():
    # Use mocks to avoid running heavy CPU workloads while proving concurrency
    slot1_entered = threading.Event()
    slot2_entered = threading.Event()
    release_work = threading.Event()

    active_count = 0
    lock = threading.Lock()

    def mock_hash_work(val):
        nonlocal active_count
        with lock:
            active_count += 1
            if active_count == 1:
                slot1_entered.set()
            elif active_count == 2:
                slot2_entered.set()
        release_work.wait(timeout=2.0)
        return "mock_hash"

    mock_hasher = MagicMock()
    mock_hasher.hash.side_effect = mock_hash_work

    threads = []
    with patch("saraswati_api.auth.security._hasher", mock_hasher):
        # Patch timeout to a short duration for fast test execution
        with patch("saraswati_api.auth.security.AUTH_TIMEOUT_SECONDS", 0.05):
            t1 = threading.Thread(target=hash_password, args=("ValidPassword123!",))
            t2 = threading.Thread(target=hash_password, args=("ValidPassword123!",))
            threads.extend([t1, t2])
            t1.start()
            t2.start()

            assert slot1_entered.wait(timeout=1.0)
            assert slot2_entered.wait(timeout=1.0)

            # 3rd caller must fail with AuthSecurityError('Authentication busy')
            with pytest.raises(AuthSecurityError) as exc_info:
                hash_password("ValidPassword123!")
            assert str(exc_info.value) == AUTH_BUSY_MESSAGE

            # Release workers
            release_work.set()
            t1.join(timeout=1.0)
            t2.join(timeout=1.0)

    # After workers finish, semaphore is released and subsequent call succeeds
    mock_hasher2 = MagicMock()
    mock_hasher2.hash.return_value = "success_hash"
    with patch("saraswati_api.auth.security._hasher", mock_hasher2):
        assert hash_password("ValidPassword123!") == "success_hash"


def test_concurrency_release_on_error():
    # If hashing backend fails, error is typed and redacted, and semaphore must still be released
    mock_hasher = MagicMock()
    mock_hasher.hash.side_effect = RuntimeError("Unexpected backend failure with secret password123")
    with patch("saraswati_api.auth.security._hasher", mock_hasher):
        with pytest.raises(AuthSecurityError) as exc_info:
            hash_password("ValidPassword123!")
        assert str(exc_info.value) == AUTH_UNAVAILABLE_MESSAGE
        assert "password123" not in str(exc_info.value)
        assert "password123" not in repr(exc_info.value)
        assert exc_info.value.__suppress_context__ is True

    # Prove BOTH 2 slots are available afterwards (not merely one)
    # Direct non-blocking semaphore acquisition must succeed twice and fail on the third
    assert AUTH_SEMAPHORE.acquire(blocking=False) is True
    assert AUTH_SEMAPHORE.acquire(blocking=False) is True
    assert AUTH_SEMAPHORE.acquire(blocking=False) is False
    AUTH_SEMAPHORE.release()
    AUTH_SEMAPHORE.release()

    # Functional proof: 2 concurrent hash operations can both acquire slots simultaneously
    slot1_entered = threading.Event()
    slot2_entered = threading.Event()
    release_work = threading.Event()
    active_count = 0
    lock = threading.Lock()

    def mock_hash_work(val):
        nonlocal active_count
        with lock:
            active_count += 1
            if active_count == 1:
                slot1_entered.set()
            elif active_count == 2:
                slot2_entered.set()
        release_work.wait(timeout=2.0)
        return "recovered_hash"

    mock_hasher2 = MagicMock()
    mock_hasher2.hash.side_effect = mock_hash_work
    t1 = threading.Thread(target=hash_password, args=("ValidPassword123!",))
    t2 = threading.Thread(target=hash_password, args=("ValidPassword123!",))
    try:
        with patch("saraswati_api.auth.security._hasher", mock_hasher2):
            t1.start()
            t2.start()
            assert slot1_entered.wait(timeout=1.0)
            assert slot2_entered.wait(timeout=1.0)
    finally:
        release_work.set()
        t1.join(timeout=1.0)
        t2.join(timeout=1.0)


# --- 5. Token Generation, Digest, and Verification Tests ---

def test_generate_session_token_format_and_randomness():
    tokens = [generate_session_token() for _ in range(20)]
    for token in tokens:
        assert len(token) == TOKEN_MIN_LENGTH == 43
        assert token.isascii()
        # Verify URL-safe characters only
        assert all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in token)

    # 20 distinct random tokens
    assert len(set(tokens)) == 20


def test_session_token_digest_valid_and_deterministic():
    token_43 = "A" * 43
    token_128 = "B" * 128

    d43 = session_token_digest(token_43)
    d128 = session_token_digest(token_128)

    assert len(d43) == 64
    assert len(d128) == 64
    assert d43 == d43.lower()
    assert d43 == hashlib.sha256(token_43.encode("ascii")).hexdigest()
    assert d128 == hashlib.sha256(token_128.encode("ascii")).hexdigest()


def test_session_token_digest_rejects_invalid_tokens():
    invalid_tokens = [
        None,
        12345,
        "short_token_less_than_43_chars",
        "C" * 129,  # exceeds 128 chars
        "A" * 42 + "+",  # contains '+' which is not urlsafe
        "A" * 42 + "/",  # contains '/'
        "A" * 42 + "=",  # contains '='
        "A" * 42 + " ",  # contains space
        "A" * 42 + "\n", # contains newline
    ]
    for bad_token in invalid_tokens:
        with pytest.raises(AuthSecurityError) as exc_info:
            session_token_digest(bad_token)  # type: ignore
        assert str(exc_info.value) == INVALID_TOKEN_MESSAGE
        # Redaction check: input is never in exception
        if isinstance(bad_token, str):
            assert bad_token not in repr(exc_info.value)


def test_verify_bootstrap_token_matches_and_mismatches():
    tok1 = "A" * 43
    tok2 = "B" * 43
    tok1_copy = "A" * 43

    with patch("saraswati_api.auth.security.hmac.compare_digest", wraps=hmac.compare_digest) as spy_compare:
        assert verify_bootstrap_token(tok1, tok1_copy) is True
        assert spy_compare.call_count == 1
        assert spy_compare.call_args.args == (tok1, tok1_copy)

        spy_compare.reset_mock()
        assert verify_bootstrap_token(tok1, tok2) is False
        assert spy_compare.call_count == 1
        assert spy_compare.call_args.args == (tok1, tok2)


def test_verify_bootstrap_token_handles_null_disabled_and_malformed():
    valid = "A" * 43

    with patch("saraswati_api.auth.security.hmac.compare_digest", wraps=hmac.compare_digest) as spy_compare:
        assert verify_bootstrap_token(None, valid) is False
        assert verify_bootstrap_token(valid, None) is False
        assert verify_bootstrap_token(None, None) is False

        # Short / malformed
        assert verify_bootstrap_token("short", valid) is False
        assert verify_bootstrap_token(valid, "short") is False
        assert verify_bootstrap_token(valid, "A" * 129) is False
        assert verify_bootstrap_token(valid, "A" * 42 + "+") is False
        assert verify_bootstrap_token(12345, valid) is False  # type: ignore
        assert verify_bootstrap_token(valid, 12345) is False  # type: ignore
        assert spy_compare.call_count == 0


@pytest.mark.parametrize("part,replacement", [
    (4, "!" * 22),
    (4, "é" * 22),
    (5, "!" * 43),
])
def test_review_malformed_phc_encoding_uses_only_dummy(part, replacement):
    """Parameter extraction alone does not validate encoded salt/digest bytes."""
    fields = DUMMY_PASSWORD_HASH.split("$")
    fields[part] = replacement
    malformed = "$".join(fields)
    backend = MagicMock()
    backend.verify.side_effect = VerificationError("Decoding failed")
    with patch("saraswati_api.auth.security._hasher", backend):
        assert verify_password("ValidPassword123!", malformed) is False
    assert backend.verify.call_count == 1
    assert backend.verify.call_args.args[0] == DUMMY_PASSWORD_HASH


def test_review_hash_backend_failure_is_typed_and_redacted():
    secret = "NeverExposePassword123!"
    backend = MagicMock()
    backend.hash.side_effect = RuntimeError("backend failure contains " + secret)
    with patch("saraswati_api.auth.security._hasher", backend):
        with pytest.raises(AuthSecurityError) as error:
            hash_password(secret)
    assert secret not in str(error.value)
    assert secret not in repr(error.value)
    assert error.value.__suppress_context__ is True


@pytest.mark.parametrize("operation", ["hash", "known_verify", "unknown_verify"])
def test_review_all_argon_paths_share_the_two_slot_budget(operation):
    pool = threading.BoundedSemaphore(2)
    assert pool.acquire(blocking=False) and pool.acquire(blocking=False)
    backend = MagicMock()
    alternate = DUMMY_PASSWORD_HASH.rsplit("$", 1)
    known_hash = alternate[0] + "$A" + alternate[1][1:]
    try:
        with patch("saraswati_api.auth.security.AUTH_SEMAPHORE", pool), \
             patch("saraswati_api.auth.security.AUTH_TIMEOUT_SECONDS", 0), \
             patch("saraswati_api.auth.security._hasher", backend):
            with pytest.raises(AuthSecurityError, match="^Authentication busy$"):
                if operation == "hash":
                    hash_password("ValidPassword123!")
                else:
                    verify_password("ValidPassword123!", known_hash if operation == "known_verify" else None)
        backend.hash.assert_not_called()
        backend.verify.assert_not_called()
    finally:
        pool.release()
        pool.release()


def test_review_phc_encoding_rejects_nonzero_pad_bits_and_padding():
    # Modifying the 22nd char from 'A' (000000) to 'B' (000001) introduces non-zero pad bits
    bad_salt = "0hae8jxhKE+dSanjbuxaMB"
    fields = DUMMY_PASSWORD_HASH.split("$")
    fields[4] = bad_salt
    bad_salt_phc = "$".join(fields)

    # Modifying the 43rd char from 'U' (010100) to 'V' (010101) adds non-zero pad bits
    bad_hash = fields[5][:-1] + "V"
    fields[4] = DUMMY_PASSWORD_HASH.split("$")[4]
    fields[5] = bad_hash
    bad_hash_phc = "$".join(fields)

    backend = MagicMock()
    with patch("saraswati_api.auth.security._hasher", backend):
        assert verify_password("ValidPassword123!", bad_salt_phc) is False
        assert verify_password("ValidPassword123!", bad_hash_phc) is False

    assert backend.verify.call_count == 2
    for call in backend.verify.call_args_list:
        assert call.args[0] == DUMMY_PASSWORD_HASH
