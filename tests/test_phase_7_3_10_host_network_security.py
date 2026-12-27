"""Phase 7.3.10 Host-Network, SSRF, Metadata, and API Auth Security Tests."""
from __future__ import annotations

import socket
import pytest
from fastapi.testclient import TestClient

from qa_agent.core.models import RunRequest
from qa_agent.exports.server import app
from qa_agent.logic.safety import SafetyError, validate_network_target_safety, validate_scope


def test_host_gateway_blocked_when_allowlist_empty(monkeypatch):
    monkeypatch.delenv("QA_ALLOWED_HOST_TARGETS", raising=False)
    ok, reason = validate_network_target_safety("http://host.docker.internal:3001/")
    assert not ok
    assert "QA_ALLOWED_HOST_TARGETS" in reason

    ok_gw, _ = validate_network_target_safety("http://gateway.docker.internal:3001/")
    assert not ok_gw


def test_host_gateway_allowlist_enforces_exact_port_and_admin_routes(monkeypatch):
    monkeypatch.setenv("QA_ALLOWED_HOST_TARGETS", "host.docker.internal:3001")

    assert validate_network_target_safety("http://host.docker.internal:3001/")[0] is True
    assert validate_network_target_safety("http://host.docker.internal:3001/catalog")[0] is True

    # Unrelated port on same host MUST be blocked
    ok_other_port, reason_port = validate_network_target_safety("http://host.docker.internal:9999/")
    assert not ok_other_port
    assert "QA_ALLOWED_HOST_TARGETS" in reason_port

    # Host-gateway admin endpoints MUST be blocked even on allowlisted port
    for admin_path in ("/admin", "/admin/users", "/actuator/env", "/metrics", "/phpmyadmin", "/console"):
        ok_admin, reason_admin = validate_network_target_safety(f"http://host.docker.internal:3001{admin_path}")
        assert not ok_admin, f"Expected {admin_path} to be blocked"
        assert "admin" in reason_admin.lower() or "administrative" in reason_admin.lower()


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://metadata/computeMetadata/v1/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://0xa9fea9fe/latest/meta-data/",
        "http://2852039166/latest/meta-data/",
        "http://10.0.0.1/",
        "http://172.16.0.10/",
        "http://192.168.1.1/",
        "http://100.64.0.1/",
        "file:///etc/passwd",
        "javascript:alert(1)",
    ],
)
def test_ssrf_metadata_private_ip_and_scheme_variants_blocked(url: str):
    ok, _ = validate_network_target_safety(url)
    assert not ok


def test_dns_rebinding_to_private_or_metadata_ip_blocked(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    ok, reason = validate_network_target_safety("https://rebind.attacker.example/app")
    assert not ok
    assert "169.254.169.254" in reason or "metadata" in reason.lower()


def test_validate_scope_rejects_unallowlisted_host_gateway(monkeypatch):
    monkeypatch.delenv("QA_ALLOWED_HOST_TARGETS", raising=False)
    req = RunRequest(url="http://host.docker.internal:8080/")
    with pytest.raises(SafetyError):
        validate_scope(req)


def test_server_authorize_constant_time_and_ssrf_endpoint_rejection(monkeypatch):
    monkeypatch.setenv("QA_API_KEY", "super_secret_release_api_key_value")
    monkeypatch.delenv("QA_ALLOWED_HOST_TARGETS", raising=False)
    client = TestClient(app)

    assert client.get("/api/runs").status_code == 401
    assert client.get("/api/runs", headers={"X-QA-API-Key": "wrong"}).status_code == 401
    assert client.get("/api/runs", headers={"X-QA-API-Key": "super_secret_release_api_key_value"}).status_code == 200

    # SSRF target blocked at API layer before browser launch
    resp = client.post(
        "/api/workflows/autonomous",
        headers={"X-QA-API-Key": "super_secret_release_api_key_value"},
        json={"url": "http://[::ffff:169.254.169.254]/latest/meta-data/"},
    )
    assert resp.status_code == 400
