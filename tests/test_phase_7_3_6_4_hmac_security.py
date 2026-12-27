"""Phase 7.3.6.4: HMAC Configuration Security Closure Test Suite.

Adversarial verification of:
1. Missing audit HMAC key (audit_key is None).
2. Empty audit HMAC key (audit_key == "").
3. Whitespace-only audit HMAC key (audit_key == "   \\t\\n").
4. Valid independent random audit key (high entropy, >= 32 chars).
5. Audit key equal to maintenance secret (KEY_REUSE_PROHIBITED).
6. Audit key shorter than minimum required length (len < 32 -> AUDIT_KEY_TOO_SHORT).
7. Hardcoded fallback absence (verified via source code inspection).
8. HMAC-SHA256 correctness (verified against stdlib hmac.new).
9. Raw maintenance secret absent from SQLite execution_lock_audit_log.
10. Raw audit key absent from SQLite execution_lock_audit_log.
11. Database disclosure resistance when no audit key is configured (secret never hashed).
12. Audit key rotation (historical entries preserved with prior key).
13. Credential key ID attribution (QA_MAINTENANCE_KEY_ID).
14. Maintenance takeover rejection when secure auditing cannot be performed (PermissionError).
"""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import secrets
from unittest.mock import patch
from uuid import uuid4

import pytest

from qa_agent.core.database import (
    MIN_AUDIT_HMAC_KEY_LENGTH,
    acquire_execution_lock,
    compute_maintenance_audit_fingerprint,
    create_isolated_in_memory_db_url,
    force_maintenance_lock_takeover,
    get_execution_lock_audit_logs,
    is_trusted_maintenance_authorization,
    validate_audit_hmac_key,
    verify_execution_lock,
)


# 1. Missing audit HMAC key
def test_scenario_01_missing_audit_hmac_key():
    """When QA_AUDIT_HMAC_KEY is missing (None):
    - In non-strict mode: uses documented non-secret credential ID without hashing secret.
    - In strict mode: fails closed with SECURITY_CONFIGURATION_MISSING.
    """
    secret = "HighEntropyMaintenanceSecret_2026_XYZ987654321"

    # Non-strict mode, no key_id -> AUTH_FP:KEY_ID:default-operator
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret}, clear=True):
        fp = compute_maintenance_audit_fingerprint(secret)
        assert fp == "AUTH_FP:KEY_ID:default-operator"
        assert secret not in fp

    # Non-strict mode, with key_id -> AUTH_FP:KEY_ID:<key_id>
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_MAINTENANCE_KEY_ID": "secops-key-v1"}, clear=True):
        fp = compute_maintenance_audit_fingerprint(secret)
        assert fp == "AUTH_FP:KEY_ID:secops-key-v1"
        assert secret not in fp

    # Strict mode -> fails closed
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_STRICT_SECURITY_CONFIG": "1"}, clear=True):
        fp = compute_maintenance_audit_fingerprint(secret)
        assert fp == "AUTH_FP:SECURITY_CONFIGURATION_MISSING"
        assert is_trusted_maintenance_authorization(secret) is False


# 2. Empty audit HMAC key
def test_scenario_02_empty_audit_hmac_key():
    """Empty audit key must be rejected and fail closed."""
    secret = "HighEntropyMaintenanceSecret_2026_XYZ987654321"

    is_valid, reason = validate_audit_hmac_key("", secret)
    assert is_valid is False
    assert reason == "EMPTY_AUDIT_KEY"

    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_AUDIT_HMAC_KEY": ""}):
        fp = compute_maintenance_audit_fingerprint(secret)
        assert fp == "AUTH_FP:EMPTY_AUDIT_KEY"
        assert is_trusted_maintenance_authorization(secret) is False


# 3. Whitespace-only audit HMAC key
def test_scenario_03_whitespace_audit_hmac_key():
    """Whitespace-only audit key must be stripped and rejected as empty."""
    secret = "HighEntropyMaintenanceSecret_2026_XYZ987654321"
    whitespace_key = "   \t  \n  "

    is_valid, reason = validate_audit_hmac_key(whitespace_key, secret)
    assert is_valid is False
    assert reason == "EMPTY_AUDIT_KEY"

    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_AUDIT_HMAC_KEY": whitespace_key}):
        fp = compute_maintenance_audit_fingerprint(secret)
        assert fp == "AUTH_FP:EMPTY_AUDIT_KEY"
        assert is_trusted_maintenance_authorization(secret) is False


# 4. Valid independent random audit key
def test_scenario_04_valid_independent_random_audit_key():
    """Valid high-entropy random key (>= 32 chars) succeeds and computes correct HMAC."""
    secret = "HighEntropyMaintenanceSecret_2026_XYZ987654321"
    audit_key = secrets.token_hex(32)  # 64 hex characters = 256 bits

    is_valid, reason = validate_audit_hmac_key(audit_key, secret)
    assert is_valid is True
    assert reason == "VALID"

    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_AUDIT_HMAC_KEY": audit_key}):
        assert is_trusted_maintenance_authorization(secret) is True
        fp = compute_maintenance_audit_fingerprint(secret)
        assert fp.startswith("AUTH_FP:")
        expected = hmac.new(audit_key.encode("utf-8"), secret.encode("utf-8"), hashlib.sha256).hexdigest()
        assert fp == f"AUTH_FP:{expected}"


# 5. Audit key equal to maintenance secret (key reuse prohibition)
def test_scenario_05_key_reuse_prohibited():
    """Reusing the maintenance secret as the HMAC key is prohibited and fails closed."""
    reused_value = "IdenticalSecretAndAuditKey_2026_SecOps!"

    is_valid, reason = validate_audit_hmac_key(reused_value, reused_value)
    assert is_valid is False
    assert reason == "KEY_REUSE_PROHIBITED"

    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": reused_value, "QA_AUDIT_HMAC_KEY": reused_value}):
        assert is_trusted_maintenance_authorization(reused_value) is False
        fp = compute_maintenance_audit_fingerprint(reused_value)
        assert fp == "AUTH_FP:KEY_REUSE_PROHIBITED"


# 6. Audit key shorter than minimum length (< 32 chars)
def test_scenario_06_audit_key_too_short():
    """Audit key with length < 32 characters must fail validation."""
    secret = "HighEntropyMaintenanceSecret_2026_XYZ987654321"
    short_key = "ShortKey_12345"  # 14 chars < 32

    assert len(short_key) < MIN_AUDIT_HMAC_KEY_LENGTH
    is_valid, reason = validate_audit_hmac_key(short_key, secret)
    assert is_valid is False
    assert reason == "AUDIT_KEY_TOO_SHORT"

    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_AUDIT_HMAC_KEY": short_key}):
        assert is_trusted_maintenance_authorization(secret) is False
        fp = compute_maintenance_audit_fingerprint(secret)
        assert fp == "AUTH_FP:AUDIT_KEY_TOO_SHORT"


# 7. Hardcoded fallback absence
def test_scenario_07_hardcoded_fallback_absence():
    """Verify that hardcoded fallback pepper string does not exist anywhere in database.py."""
    db_py_path = Path("qa_agent/core/database.py")
    assert db_py_path.exists()
    content = db_py_path.read_text(encoding="utf-8")

    forbidden_tokens = [
        "QA_AGENT_SECURE_HMAC_AUDIT_PEPPER",
        "DISCLOSURE_RESISTANT",
        "PEPPER_V1",
        "DEFAULT_HMAC_KEY",
        "FALLBACK_HMAC_KEY",
    ]
    for token in forbidden_tokens:
        assert token not in content, f"Forbidden hardcoded token '{token}' found in qa_agent/core/database.py!"


# 8. HMAC-SHA256 correctness
def test_scenario_08_hmac_sha256_correctness():
    """Verify exact standard library HMAC-SHA256 output across multiple test vectors."""
    test_vectors = [
        ("secret_alpha_12345678901234567890", secrets.token_hex(20)),
        ("another_operator_secret_value_2026", "a" * 32),
        ("special_!@#$%^&*()_+~`|}{[]:;?><,.", "b" * 64),
    ]

    for sec, key in test_vectors:
        with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": sec, "QA_AUDIT_HMAC_KEY": key}):
            fp = compute_maintenance_audit_fingerprint(sec)
            expected_hex = hmac.new(key.encode("utf-8"), sec.encode("utf-8"), hashlib.sha256).hexdigest()
            assert fp == f"AUTH_FP:{expected_hex}"


# 9. Raw maintenance secret absent from SQLite execution_lock_audit_log
def test_scenario_09_raw_maintenance_secret_absent_from_sqlite():
    """Raw maintenance secret must never appear in execution_lock_audit_log table."""
    secret = "SuperSensitiveMaintenanceKey_NeverStoreMeInPlainText999!"
    audit_key = secrets.token_hex(32)
    db_url = create_isolated_in_memory_db_url("audit_no_secret")
    exec_id = f"exec_leak_{uuid4().hex[:8]}"

    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_AUDIT_HMAC_KEY": audit_key}):
        acquire_execution_lock(exec_id, "token_1", db_url=db_url)
        force_maintenance_lock_takeover(exec_id, "token_2", secret, db_url=db_url)

        logs = get_execution_lock_audit_logs(exec_id, db_url=db_url)
        assert len(logs) >= 1
        for row in logs:
            for col_name, col_val in row.items():
                assert secret not in str(col_val), f"Raw secret leaked into column {col_name}: {col_val}"


# 10. Raw audit key absent from SQLite execution_lock_audit_log
def test_scenario_10_raw_audit_key_absent_from_sqlite():
    """Raw audit HMAC key must never appear in execution_lock_audit_log table."""
    secret = "HighEntropyMaintenanceSecret_2026_XYZ987654321"
    audit_key = "UltraSecretAuditHmacKey_DoNotLeakToDatabaseCol_12345"
    db_url = create_isolated_in_memory_db_url("audit_no_audit_key")
    exec_id = f"exec_leak_ak_{uuid4().hex[:8]}"

    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_AUDIT_HMAC_KEY": audit_key}):
        acquire_execution_lock(exec_id, "token_1", db_url=db_url)
        force_maintenance_lock_takeover(exec_id, "token_2", secret, db_url=db_url)

        logs = get_execution_lock_audit_logs(exec_id, db_url=db_url)
        assert len(logs) >= 1
        for row in logs:
            for col_name, col_val in row.items():
                assert audit_key not in str(col_val), f"Raw audit key leaked into column {col_name}: {col_val}"


# 11. Database disclosure resistance with no audit key
def test_scenario_11_disclosure_resistance_without_audit_key():
    """When no audit key is configured, non-secret credential ID attribution is used.
    
    The authorization secret is NEVER hashed or stored into the database, completely
    preventing any offline dictionary or rainbow table attacks in case of database leakage.
    """
    secret = "low_entropy_secret_1234"
    db_url = create_isolated_in_memory_db_url("no_audit_key_disc")
    exec_id = f"exec_no_ak_{uuid4().hex[:8]}"

    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_MAINTENANCE_KEY_ID": "key-2026-q1"}, clear=True):
        acquire_execution_lock(exec_id, "owner_old", db_url=db_url)
        force_maintenance_lock_takeover(exec_id, "owner_new", secret, db_url=db_url)

        logs = get_execution_lock_audit_logs(exec_id, db_url=db_url)
        assert len(logs) >= 1
        stored_auth = logs[0]["operator_authorization"]

        # Fingerprint is simply non-secret credential attribution
        assert stored_auth == "AUTH_FP:KEY_ID:key-2026-q1"

        # Neither the raw secret nor any one-way hash of it was stored
        assert secret not in stored_auth
        ordinary_sha256 = hashlib.sha256(secret.encode()).hexdigest()
        assert ordinary_sha256 not in stored_auth


# 12. Audit key rotation
def test_scenario_12_audit_key_rotation():
    """Audit key rotation retains historical entries intact while signing new entries under new key."""
    secret = "HighEntropyMaintenanceSecret_2026_XYZ987654321"
    audit_key_v1 = "AuditKey_Rotation_Epoch_01_ABCDEF1234567890"
    audit_key_v2 = "AuditKey_Rotation_Epoch_02_ZYXWVU0987654321"

    db_url = create_isolated_in_memory_db_url("rot_preserve")
    exec_id = f"exec_rot_{uuid4().hex[:8]}"

    # Event 1 under Key V1
    with patch.dict(os.environ, {
        "QA_MAINTENANCE_KEY": secret,
        "QA_AUDIT_HMAC_KEY": audit_key_v1,
        "QA_MAINTENANCE_KEY_ID": "secops-key-v1",
    }):
        acquire_execution_lock(exec_id, "token_1", db_url=db_url)
        force_maintenance_lock_takeover(exec_id, "token_2", secret, db_url=db_url)

    # Event 2 under Key V2
    with patch.dict(os.environ, {
        "QA_MAINTENANCE_KEY": secret,
        "QA_AUDIT_HMAC_KEY": audit_key_v2,
        "QA_MAINTENANCE_KEY_ID": "secops-key-v2",
    }):
        force_maintenance_lock_takeover(exec_id, "token_3", secret, db_url=db_url)

    logs = get_execution_lock_audit_logs(exec_id, db_url=db_url)
    assert len(logs) == 2

    # Verify event 1 preserved V1 HMAC
    hmac_v1 = hmac.new(audit_key_v1.encode(), secret.encode(), hashlib.sha256).hexdigest()
    assert logs[0]["operator_authorization"] == f"AUTH_FP:KEY_ID:secops-key-v1:{hmac_v1}"

    # Verify event 2 used V2 HMAC
    hmac_v2 = hmac.new(audit_key_v2.encode(), secret.encode(), hashlib.sha256).hexdigest()
    assert logs[1]["operator_authorization"] == f"AUTH_FP:KEY_ID:secops-key-v2:{hmac_v2}"


# 13. Credential key ID attribution
def test_scenario_13_credential_key_id_attribution():
    """Verify that QA_MAINTENANCE_KEY_ID is included in the fingerprint when configured."""
    secret = "HighEntropyMaintenanceSecret_2026_XYZ987654321"
    audit_key = secrets.token_hex(32)
    key_id = "cluster-us-east-secops-01"

    with patch.dict(os.environ, {
        "QA_MAINTENANCE_KEY": secret,
        "QA_AUDIT_HMAC_KEY": audit_key,
        "QA_MAINTENANCE_KEY_ID": key_id,
    }):
        fp = compute_maintenance_audit_fingerprint(secret)
        expected_hmac = hmac.new(audit_key.encode(), secret.encode(), hashlib.sha256).hexdigest()
        assert fp == f"AUTH_FP:KEY_ID:{key_id}:{expected_hmac}"

    # When key_id is not set, format omits KEY_ID prefix
    with patch.dict(os.environ, {
        "QA_MAINTENANCE_KEY": secret,
        "QA_AUDIT_HMAC_KEY": audit_key,
    }, clear=True):
        fp_no_id = compute_maintenance_audit_fingerprint(secret)
        expected_hmac = hmac.new(audit_key.encode(), secret.encode(), hashlib.sha256).hexdigest()
        assert fp_no_id == f"AUTH_FP:{expected_hmac}"


# 14. Maintenance takeover rejection when secure auditing cannot be performed
def test_scenario_14_takeover_rejection_on_audit_failure():
    """force_maintenance_lock_takeover raises PermissionError and preserves existing lock when audit fails."""
    secret = "HighEntropyMaintenanceSecret_2026_XYZ987654321"
    db_url = create_isolated_in_memory_db_url("rejection_test")
    exec_id = f"exec_rej_{uuid4().hex[:8]}"

    # Setup initial lock
    assert acquire_execution_lock(exec_id, "legitimate_controller", db_url=db_url) is True

    # Subcase A: Key reuse
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_AUDIT_HMAC_KEY": secret}):
        with pytest.raises(PermissionError, match="untrusted operator maintenance authorization"):
            force_maintenance_lock_takeover(exec_id, "hostile_takeover", secret, db_url=db_url)
        assert verify_execution_lock(exec_id, "legitimate_controller", db_url=db_url) is True

    # Subcase B: Audit key too short
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_AUDIT_HMAC_KEY": "too_short"}):
        with pytest.raises(PermissionError, match="untrusted operator maintenance authorization"):
            force_maintenance_lock_takeover(exec_id, "hostile_takeover", secret, db_url=db_url)
        assert verify_execution_lock(exec_id, "legitimate_controller", db_url=db_url) is True

    # Subcase C: Strict mode with missing audit key
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_STRICT_SECURITY_CONFIG": "1"}, clear=True):
        with pytest.raises(PermissionError, match="untrusted operator maintenance authorization"):
            force_maintenance_lock_takeover(exec_id, "hostile_takeover", secret, db_url=db_url)
        assert verify_execution_lock(exec_id, "legitimate_controller", db_url=db_url) is True

    # Subcase D: Empty audit key
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": secret, "QA_AUDIT_HMAC_KEY": ""}):
        with pytest.raises(PermissionError, match="untrusted operator maintenance authorization"):
            force_maintenance_lock_takeover(exec_id, "hostile_takeover", secret, db_url=db_url)
        assert verify_execution_lock(exec_id, "legitimate_controller", db_url=db_url) is True

