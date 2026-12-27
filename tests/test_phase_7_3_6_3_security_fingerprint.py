"""Phase 7.3.6.3: Security Fingerprint & Regression Verification Closure Test Suite.

Adversarial and property tests for:
1. Authorization audit fingerprint security (HMAC-SHA256 vs offline dictionary attacks).
2. Key reuse prohibition (QA_MAINTENANCE_KEY != QA_AUDIT_HMAC_KEY).
3. Fail-closed security configuration semantics.
4. Database disclosure and offline guessing resistance.
5. Key rotation and credential key ID tracking.
6. Audit history preservation and non-leakage of raw secrets.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from unittest.mock import patch
from uuid import uuid4

import pytest

from qa_agent.core.database import (
    acquire_execution_lock,
    compute_maintenance_audit_fingerprint,
    create_isolated_in_memory_db_url,
    force_maintenance_lock_takeover,
    get_execution_lock_audit_logs,
    is_trusted_maintenance_authorization,
    verify_execution_lock,
)


def test_hmac_audit_fingerprint_never_logs_raw_secret():
    """Verify that compute_maintenance_audit_fingerprint never stores or logs the raw secret."""
    secret = "TopSecretOperatorKey2026!#"
    audit_key = "DedicatedAuditKey_ABC123456789_SECURE_256BIT"

    with patch.dict(os.environ, {"QA_AUDIT_HMAC_KEY": audit_key, "QA_MAINTENANCE_KEY": secret}):
        fp = compute_maintenance_audit_fingerprint(secret)
        assert fp.startswith("AUTH_FP:")
        assert secret not in fp
        assert audit_key not in fp

        # Verify exact HMAC-SHA256 computation
        expected_hmac = hmac.new(audit_key.encode("utf-8"), secret.encode("utf-8"), hashlib.sha256).hexdigest()
        assert fp == f"AUTH_FP:{expected_hmac}"


def test_key_reuse_prohibition():
    """Verify that reusing the maintenance secret as the HMAC key is strictly prohibited and fails closed."""
    reused_secret = "SharedSameSecretToken999_SuperLongSecureKey"

    # Both set to the exact same value
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": reused_secret, "QA_AUDIT_HMAC_KEY": reused_secret}):
        # Authorization check MUST fail closed
        assert is_trusted_maintenance_authorization(reused_secret) is False

        # Fingerprint computation MUST return key reuse prohibited marker
        fp = compute_maintenance_audit_fingerprint(reused_secret)
        assert fp == "AUTH_FP:KEY_REUSE_PROHIBITED"

        # Lock takeover with reused key MUST be rejected
        db_url = create_isolated_in_memory_db_url("reuse_test")
        exec_id = f"exec_reuse_{uuid4().hex[:8]}"
        assert acquire_execution_lock(exec_id, "ctrl_1", db_url=db_url) is True

        with pytest.raises(PermissionError):
            force_maintenance_lock_takeover(
                execution_id=exec_id,
                new_lock_token="ctrl_2",
                operator_authorization=reused_secret,
                db_url=db_url,
            )

        # Ownership unchanged
        assert verify_execution_lock(exec_id, "ctrl_1", db_url=db_url) is True


def test_fail_closed_on_missing_security_configuration():
    """Verify strict fail-closed semantics when required security configuration is missing."""
    configured_key = "OperatorSecret_2026_Prod"

    # 1. Missing QA_MAINTENANCE_KEY
    with patch.dict(os.environ, {}, clear=True):
        assert is_trusted_maintenance_authorization(configured_key) is False
        assert is_trusted_maintenance_authorization("") is False
        assert is_trusted_maintenance_authorization(None) is False

    # 2. Strict mode missing QA_AUDIT_HMAC_KEY
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": configured_key, "QA_STRICT_SECURITY_CONFIG": "1"}, clear=True):
        assert is_trusted_maintenance_authorization(configured_key) is False
        fp = compute_maintenance_audit_fingerprint(configured_key)
        assert fp == "AUTH_FP:SECURITY_CONFIGURATION_MISSING"

        db_url = create_isolated_in_memory_db_url("strict_test")
        exec_id = f"exec_strict_{uuid4().hex[:8]}"
        acquire_execution_lock(exec_id, "c1", db_url=db_url)
        with pytest.raises(PermissionError):
            force_maintenance_lock_takeover(exec_id, "c2", configured_key, db_url=db_url)


def test_database_disclosure_offline_guessing_resistance():
    """Demonstrate why HMAC-SHA256 neutralizes offline dictionary attacks whereas ordinary SHA-256 is vulnerable.
    
    If the SQLite audit log is leaked:
    - Ordinary SHA-256: Attacker precomputes dictionary hashes and easily finds matching hash.
    - HMAC-SHA256: Attacker cannot compute HMAC without the separate QA_AUDIT_HMAC_KEY,
      preventing offline dictionary/rainbow table attacks even on low-entropy secrets.
    """
    low_entropy_secret = "password123"
    audit_hmac_key = "HighEntropySecretAuditKey_8f293b04c2"

    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": low_entropy_secret, "QA_AUDIT_HMAC_KEY": audit_hmac_key}):
        db_url = create_isolated_in_memory_db_url("disclosure_test")
        exec_id = f"exec_disc_{uuid4().hex[:8]}"

        # Execute takeover and inspect persisted audit log
        assert acquire_execution_lock(exec_id, "owner_old", db_url=db_url) is True
        assert force_maintenance_lock_takeover(exec_id, "owner_new", low_entropy_secret, db_url=db_url) is True

        audit_logs = get_execution_lock_audit_logs(exec_id, db_url=db_url)
        assert len(audit_logs) >= 1
        stored_fp = audit_logs[0]["operator_authorization"]
        assert stored_fp.startswith("AUTH_FP:")

        # 1. Attacker performs offline dictionary search using ordinary SHA-256
        dictionary = ["admin", "root", "123456", "password", "password123", "secret"]
        sha256_dictionary_hashes = {hashlib.sha256(w.encode()).hexdigest(): w for w in dictionary}

        # Stored fingerprint does NOT match ordinary SHA-256 hash of password123!
        ordinary_sha256 = hashlib.sha256(low_entropy_secret.encode()).hexdigest()
        assert stored_fp != f"AUTH_FP:{ordinary_sha256}"
        assert ordinary_sha256 not in stored_fp

        # Offline dictionary guessing against the stored hash FAILS completely
        raw_hash_in_log = stored_fp.replace("AUTH_FP:", "")
        assert raw_hash_in_log not in sha256_dictionary_hashes

        # 2. Only someone possessing the separate audit_hmac_key can verify the fingerprint
        computed_hmac = hmac.new(audit_hmac_key.encode(), low_entropy_secret.encode(), hashlib.sha256).hexdigest()
        assert stored_fp == f"AUTH_FP:{computed_hmac}"


def test_key_rotation_and_key_id_tracking():
    """Verify secret rotation, audit key rotation, and optional key ID attribution."""
    secret_v1 = "MaintenanceSecret_V1_Alpha"
    secret_v2 = "MaintenanceSecret_V2_Beta"
    audit_key_v1 = "AuditKey_2026_Q1_SuperSecureKey12345"
    audit_key_v2 = "AuditKey_2026_Q2_SuperSecureKey12345"

    db_url = create_isolated_in_memory_db_url("rotation_test")
    exec_id = f"exec_rot_{uuid4().hex[:8]}"

    # Phase 1: Takeover under V1 configuration with key ID
    with patch.dict(os.environ, {
        "QA_MAINTENANCE_KEY": secret_v1,
        "QA_AUDIT_HMAC_KEY": audit_key_v1,
        "QA_MAINTENANCE_KEY_ID": "secops-key-v1",
    }):
        assert acquire_execution_lock(exec_id, "token_1", db_url=db_url) is True
        assert force_maintenance_lock_takeover(exec_id, "token_2", secret_v1, reason="Takeover V1", db_url=db_url) is True

    # Phase 2: Key rotation to V2 configuration
    with patch.dict(os.environ, {
        "QA_MAINTENANCE_KEY": secret_v2,
        "QA_AUDIT_HMAC_KEY": audit_key_v2,
        "QA_MAINTENANCE_KEY_ID": "secops-key-v2",
    }):
        # Old secret is now rejected
        assert is_trusted_maintenance_authorization(secret_v1) is False
        # New secret is accepted
        assert is_trusted_maintenance_authorization(secret_v2) is True

        assert force_maintenance_lock_takeover(exec_id, "token_3", secret_v2, reason="Takeover V2", db_url=db_url) is True

    # Verify audit history maintains distinct historical entries
    audit_logs = get_execution_lock_audit_logs(exec_id, db_url=db_url)
    assert len(audit_logs) == 2

    # Entry 1: attributed to secops-key-v1 with audit_key_v1 HMAC
    hmac_v1 = hmac.new(audit_key_v1.encode(), secret_v1.encode(), hashlib.sha256).hexdigest()
    assert audit_logs[0]["operator_authorization"] == f"AUTH_FP:KEY_ID:secops-key-v1:{hmac_v1}"

    # Entry 2: attributed to secops-key-v2 with audit_key_v2 HMAC
    hmac_v2 = hmac.new(audit_key_v2.encode(), secret_v2.encode(), hashlib.sha256).hexdigest()
    assert audit_logs[1]["operator_authorization"] == f"AUTH_FP:KEY_ID:secops-key-v2:{hmac_v2}"

    # Neither log leaked the raw secret
    assert secret_v1 not in audit_logs[0]["operator_authorization"]
    assert secret_v2 not in audit_logs[1]["operator_authorization"]

