"""
Automated Security & Credential Hardening Tests for Phase 2.1.
Covers encryption, master key validation, legacy migration, idempotency,
API authentication/authorization, secret masking, log redaction, and missing-password safety.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest
from cryptography.exceptions import InvalidTag


def test_master_key_rejects_default_and_weak_keys(monkeypatch):
    from app.security.crypto import MasterKeyConfigurationError, encrypt_secret, validate_master_key

    for bad_key in (
        "",
        "short",
        "mock-master-key-must-be-changed-in-prod-32bytes!",
        "change-this-to-a-secure-32-byte-base64-key-in-production",
        "changeme",
    ):
        monkeypatch.setenv("LINKPILOT_MASTER_KEY", bad_key)
        with pytest.raises(MasterKeyConfigurationError):
            validate_master_key()
        with pytest.raises(MasterKeyConfigurationError):
            encrypt_secret("MySecret@123")


def test_password_encryption_and_wrong_key_rejection(monkeypatch, tmp_path):
    from app.agent.site_playbooks import get_verified_password, record_site_playbook
    from app.security.crypto import decrypt_vault_value, encrypt_vault_value

    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase21-strong-key-alpha-32-bytes!!")
    pb_file = tmp_path / "playbooks.json"
    vault_file = tmp_path / "agent_credential_vault.json"

    record_site_playbook(
        "example.org",
        auth_url="https://example.org/login",
        verified_email="user@example.org",
        verified_password="SuperSecretPassword!99",
        playbook_path=str(pb_file),
    )

    # Playbook file must NOT contain plaintext password; only vault_secret_ref
    pb_raw = pb_file.read_text(encoding="utf-8")
    assert "SuperSecretPassword!99" not in pb_raw
    pb_data = json.loads(pb_raw)
    assert pb_data["example.org"]["vault_secret_ref"].startswith("vault:pb:example.org:")
    assert "credentials" not in pb_data["example.org"]

    # Vault file stores encrypted enc:v1: payload, never plaintext
    vault_raw = vault_file.read_text(encoding="utf-8")
    assert "SuperSecretPassword!99" not in vault_raw
    assert "enc:v1:" in vault_raw

    # Authorized lookup decrypts cleanly
    assert get_verified_password("example.org", "user@example.org", playbook_path=str(pb_file)) == "SuperSecretPassword!99"

    # Wrong key must reject decryption
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase21-wrong-key-beta-32-bytes!!!!")
    with pytest.raises(InvalidTag):
        get_verified_password("example.org", "user@example.org", playbook_path=str(pb_file))

    enc = encrypt_vault_value("AnotherSecret!42")
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase21-strong-key-alpha-32-bytes!!")
    with pytest.raises(InvalidTag):
        decrypt_vault_value(enc)


def test_legacy_playbook_migration_backup_idempotency_and_compat(monkeypatch, tmp_path):
    from app.agent.site_playbooks import (
        get_site_playbook,
        get_verified_password,
        migrate_legacy_playbooks,
    )
    from app.security.crypto import MasterKeyConfigurationError

    pb_file = tmp_path / "agent_site_playbooks.json"
    legacy_payload = {
        "legacy-site.com": {
            "domain": "legacy-site.com",
            "platform_family": "xenforo",
            "auth_url": "https://legacy-site.com/login",
            "credentials": {"owner@brand.com": "LegacyPlainPass!1"},
            "success_count": 3,
        }
    }
    pb_file.write_text(json.dumps(legacy_payload, indent=2), encoding="utf-8")

    # Fails safely if master key is invalid/mock
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "change-this-to-a-secure-32-byte-base64-key-in-production")
    with pytest.raises(MasterKeyConfigurationError):
        migrate_legacy_playbooks(str(pb_file))
    # Original legacy file untouched on failure
    assert "LegacyPlainPass!1" in pb_file.read_text(encoding="utf-8")

    # Backward compatibility: legacy unmigrated entry still readable before migration
    assert get_verified_password("legacy-site.com", "owner@brand.com", playbook_path=str(pb_file)) == "LegacyPlainPass!1"

    # Run migration with valid key
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase21-migration-key-32-bytes-valid!")
    report1 = migrate_legacy_playbooks(str(pb_file))
    assert report1["status"] == "MIGRATED"
    assert report1["credentials_migrated"] == 1
    assert report1["failed"] == 0
    assert report1["backup_path"] is not None
    assert Path(report1["backup_path"]).exists()
    assert "LegacyPlainPass!1" not in json.dumps(report1)

    # Plaintext removed from playbooks, associations preserved, password decrypts
    assert "LegacyPlainPass!1" not in pb_file.read_text(encoding="utf-8")
    loaded = get_site_playbook("legacy-site.com", playbook_path=str(pb_file))
    assert loaded["platform_family"] == "xenforo"
    assert loaded["success_count"] == 3
    assert loaded["vault_secret_ref"].startswith("vault:pb:legacy-site.com:")
    assert get_verified_password("legacy-site.com", "owner@brand.com", playbook_path=str(pb_file)) == "LegacyPlainPass!1"

    # Idempotent second run
    report2 = migrate_legacy_playbooks(str(pb_file))
    assert report2["status"] == "ALREADY_MIGRATED"
    assert report2["credentials_migrated"] == 0
    assert report2["already_migrated"] == 1
    assert report2["backup_path"] is None


def test_campaign_store_encryption_masking_and_migration(monkeypatch):
    from app.agent.campaign_store import (
        _RAM_CAMPAIGNS,
        claim_next_agent_task,
        create_agent_campaign,
        get_agent_campaign,
        migrate_legacy_campaigns,
    )

    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase21-campaign-key-32-bytes-valid!")
    kit = {
        "project_url": "https://examplebrand.com/",
        "brand_name": "ExampleBrand",
        "contact_email": "hello@examplebrand.com",
        "signup_password": "CampaignSecret#2026",
    }
    camp = create_agent_campaign(kit, [{"target_url": "https://about.me/"}])
    cid = camp["campaign_id"]

    # Stored RAM doc must not hold plaintext password
    raw_stored = _RAM_CAMPAIGNS[cid]["project_kit"]
    assert raw_stored["signup_password"] == "********"
    assert str(raw_stored["signup_password_enc"]).startswith("enc:v1:")

    # Ordinary get_agent_campaign masks secret and strips ciphertext
    public_camp = get_agent_campaign(cid, include_secrets=False)
    assert public_camp["project_kit"]["signup_password"] == "********"
    assert "signup_password_enc" not in public_camp["project_kit"]

    # Authorized worker claim decrypts password for execution and strips ciphertext
    claimed = claim_next_agent_task(cid, worker_id="worker-a")
    assert claimed["status"] == "OK"
    assert claimed["project_kit"]["signup_password"] == "CampaignSecret#2026"
    assert "signup_password_enc" not in claimed["project_kit"]

    # Legacy unmigrated campaign in RAM migrates cleanly
    _RAM_CAMPAIGNS[cid]["project_kit"].pop("signup_password_enc", None)
    _RAM_CAMPAIGNS[cid]["project_kit"]["signup_password"] = "LegacyCampPwd!9"
    mig = migrate_legacy_campaigns()
    assert mig["campaigns_migrated"] >= 1
    assert _RAM_CAMPAIGNS[cid]["project_kit"]["signup_password"] == "********"
    assert str(_RAM_CAMPAIGNS[cid]["project_kit"]["signup_password_enc"]).startswith("enc:v1:")


def test_api_authentication_and_task_authorization(monkeypatch):
    from app.web.server import handle_web_request

    monkeypatch.setenv("LINKPILOT_ENV", "production")
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase21-api-master-key-32-bytes-ok!")
    monkeypatch.setenv("LINKPILOT_AGENT_API_TOKEN", "super-secret-agent-token-12345")
    valid_hdr = {"Authorization": "Bearer super-secret-agent-token-12345"}
    bad_hdr = {"Authorization": "Bearer wrong-token"}

    # 1. Unauthorized requests rejected by default (401)
    for method, path in (
        ("GET", "/api/agent/campaigns/latest"),
        ("POST", "/api/agent/autofill-project"),
        ("POST", "/api/agent/campaigns"),
        ("POST", "/api/agent/next-task"),
        ("POST", "/api/agent/update-task"),
        ("POST", "/api/agent/reset-tasks"),
    ):
        code, _, res = handle_web_request(method, path, raw_body="{}")
        assert code == 401
        assert res["status"] == "FAILED"
        code_bad, _, _ = handle_web_request(method, path, raw_body="{}", headers=bad_hdr)
        assert code_bad == 401

    # 2. Authorized campaign creation masks password
    c_body = json.dumps({
        "project_url": "https://examplebrand.com",
        "fetch_live": False,
        "overrides": {"signup_password": "ApiSecretPwd!88"},
        "targets": [{"target_url": "https://about.me/"}],
    })
    code, _, camp = handle_web_request("POST", "/api/agent/campaigns", raw_body=c_body, headers=valid_hdr)
    assert code == 200
    assert camp["project_kit"]["signup_password"] == "********"
    cid = camp["campaign_id"]

    # 3. Unauthorized task claiming without worker_id rejected (400)
    code, _, _ = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": cid}), headers=valid_hdr
    )
    assert code == 400

    # 4. Authorized worker-1 claims task
    code, _, claim = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": cid, "worker_id": "worker-1"}), headers=valid_hdr
    )
    assert code == 200
    tid = claim["task"]["task_id"]

    # 5. Unauthorized worker-2 cannot modify worker-1's RUNNING task (403)
    code, _, forbid = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({"campaign_id": cid, "task_id": tid, "worker_id": "worker-2", "status": "SKIPPED"}),
        headers=valid_hdr,
    )
    assert code == 403
    assert forbid["status"] == "FAILED"

    # 6. Authorized worker-1 can update its own task
    code, _, ok_upd = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({"campaign_id": cid, "task_id": tid, "worker_id": "worker-1", "status": "SUBMITTED"}),
        headers=valid_hdr,
    )
    assert code == 200
    assert ok_upd["task"]["status"] == "SUBMITTED"


def test_missing_password_never_fabricated_in_dom_planner():
    from app.agent.dom_planner import plan_form_actions

    login_dom: Dict[str, Any] = {
        "page_title": "Sign In",
        "h1": "Log In",
        "fields": [
            {"selector": "#em", "form_idx": 0, "tag": "input", "type": "email", "autocomplete": "email"},
            {"selector": "#pw", "form_idx": 0, "tag": "input", "type": "password", "autocomplete": "current-password"},
        ],
        "buttons": [{"selector": "#sub", "form_idx": 0, "type": "submit", "text": "Log In"}],
        "links": [],
    }

    for bad_pwd in ("", "********"):
        plan = plan_form_actions(
            login_dom,
            project_kit={"contact_email": "user@example.com", "signup_password": bad_pwd},
            submission_type="Profile Creation",
            page_url="https://example.com/login",
        )
        assert plan["mode"] == "NEEDS_USER_CREDENTIALS"
        assert plan["fills"] == []
        assert plan["submit_selector"] is None


def test_log_redaction_and_no_otp_printing(monkeypatch, capsys):
    from app.agent.runner import _wait_or_prompt_on_gate
    from app.monitoring.logger import redact_secrets

    raw_msg = (
        "Authorization: Bearer tok_secret_123 password=MyPass99 signup_password=CampPass88 "
        'otp_code="739104" {"password": "JsonSecret1"} https://site.com/verify?token=abc999'
    )
    clean = redact_secrets(raw_msg)
    for secret in ("tok_secret_123", "MyPass99", "CampPass88", "739104", "JsonSecret1", "abc999"):
        assert secret not in clean

    # Verify runner does not print OTP digits when auto-filling from IMAP
    class FakePage:
        url = "https://example.com/otp"

        def title(self):
            return "Verify OTP"

        def wait_for_timeout(self, _ms):
            return None

        def evaluate(self, js, *_args):
            if "DOM_EXTRACTION_JS" in str(js) or "visible_captcha_reason" in str(js):
                return {"fields": [], "buttons": [], "links": [], "visible_text_sample": "", "otp_filled_len": 0}
            return True

    monkeypatch.setattr(
        "app.agent.runner.poll_inbox_for_verification",
        lambda **_kw: {"otp_code": "847291", "subject": "Your code"},
    )
    monkeypatch.setattr("app.agent.runner._fill_otp_code_in_page", lambda *_a, **_kw: True)
    monkeypatch.setattr(
        "app.agent.runner.detect_human_verification_gate",
        lambda *_a, **_kw: {"gated": False, "gate_type": None, "reason": ""},
    )

    res = _wait_or_prompt_on_gate(
        FakePage(),
        {"gate_type": "OTP_OR_EMAIL_VERIFY", "reason": "OTP required"},
        "Task #1",
        interactive=False,
        skip_gated=False,
        gate_wait_seconds=10,
        target_domain="example.com",
        auth_email="user@example.com",
        imap_password="app-password",
    )
    assert res == "cleared"
    captured = capsys.readouterr()
    assert "847291" not in captured.out
    assert "847291" not in captured.err


def test_admin_override_authorization_enforcement(monkeypatch):
    from app.web.server import handle_web_request

    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase212-master-key-32-bytes-ok!")
    monkeypatch.setenv("LINKPILOT_AGENT_API_TOKEN", "worker-token-only-12345")
    monkeypatch.delenv("LINKPILOT_AGENT_ADMIN_TOKEN", raising=False)
    w_hdr = {"Authorization": "Bearer worker-token-only-12345"}

    c_body = json.dumps({
        "project_url": "https://examplebrand.com",
        "fetch_live": False,
        "targets": [{"target_url": "https://about.me/"}],
    })
    code, _, camp = handle_web_request("POST", "/api/agent/campaigns", raw_body=c_body, headers=w_hdr)
    assert code == 200
    cid = camp["campaign_id"]

    # Worker 1 claims RUNNING task
    code, _, claim = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": cid, "worker_id": "worker-1"}), headers=w_hdr
    )
    assert code == 200
    tid = claim["task"]["task_id"]

    # Worker 2 without override -> 403
    code, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({"campaign_id": cid, "task_id": tid, "worker_id": "worker-2", "status": "SKIPPED"}),
        headers=w_hdr,
    )
    assert code == 403

    # Worker 2 with admin_override=True -> still 403
    code, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({
            "campaign_id": cid,
            "task_id": tid,
            "worker_id": "worker-2",
            "status": "SKIPPED",
            "admin_override": True,
        }),
        headers=w_hdr,
    )
    assert code == 403

    # Worker 2 with forged admin role -> still 403
    forged_hdr = {**w_hdr, "X-Role": "admin", "X-Admin-Token": "forged-admin"}
    code, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({
            "campaign_id": cid,
            "task_id": tid,
            "worker_id": "worker-2",
            "role": "admin",
            "status": "SKIPPED",
            "admin_override": True,
        }),
        headers=forged_hdr,
    )
    assert code == 403

    # Same token as worker token cannot grant admin privileges -> still 403
    monkeypatch.setenv("LINKPILOT_AGENT_ADMIN_TOKEN", "worker-token-only-12345")
    same_hdr = {**w_hdr, "X-Admin-Token": "worker-token-only-12345"}
    code, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({
            "campaign_id": cid,
            "task_id": tid,
            "worker_id": "worker-2",
            "status": "SKIPPED",
            "admin_override": True,
        }),
        headers=same_hdr,
    )
    assert code == 403

    # Separate valid admin token succeeds -> 200
    monkeypatch.setenv("LINKPILOT_AGENT_ADMIN_TOKEN", "separate-admin-token-99999")
    admin_hdr = {**w_hdr, "X-Admin-Token": "separate-admin-token-99999"}
    code, _, upd = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({
            "campaign_id": cid,
            "task_id": tid,
            "worker_id": "worker-2",
            "status": "SKIPPED",
        }),
        headers=admin_hdr,
    )
    assert code == 200
    assert upd["task"]["status"] == "SKIPPED"


def test_cookie_session_and_exception_redaction():
    from app.monitoring.logger import redact_secrets, sanitize_exception

    header_log = "Cookie: sessionid=sess_abc_123; SID=sid_xyz_999\nSet-Cookie: __Secure-1PSID=sec_cookie_val; Path=/"
    query_log = "GET https://example.com/cb?cookie=ck123&cookies=ck456&PHPSESSID=php789&token=tok000"
    json_log = '{"cookie": "j_ck_1", "session_id": "j_sess_2", "admin_token": "j_adm_3"}'
    unrelated_log = "INFO | Task #1 completed successfully on example.com (DA 42.0)"

    for text in (header_log, query_log, json_log):
        red = redact_secrets(text)
        for secret in ("sess_abc_123", "sid_xyz_999", "sec_cookie_val", "ck123", "ck456", "php789", "tok000", "j_ck_1", "j_sess_2", "j_adm_3"):
            assert secret not in red

    assert redact_secrets(unrelated_log) == unrelated_log

    exc = RuntimeError("HTTP 500 at https://api.example.com?token=exc_tok_77&password=exc_pwd_88")
    clean_exc = sanitize_exception(exc)
    assert "exc_tok_77" not in clean_exc
    assert "exc_pwd_88" not in clean_exc


def test_cli_hidden_prompt_never_prints_secrets(monkeypatch):
    from typer.testing import CliRunner
    from app.commands.cli import app as cli_app

    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase212-cli-key-32-bytes-valid!!")
    captured = {}

    def fake_record(domain, **kwargs):
        captured["domain"] = domain
        captured["verified_password"] = kwargs.get("verified_password")
        return {"domain": domain}

    monkeypatch.setattr("app.agent.site_playbooks.record_site_playbook", fake_record)

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        ["agent", "save-cred", "--domain", "example.com", "--email", "u@example.com"],
        input="HiddenPromptSecret!42\n",
    )
    assert res.exit_code == 0
    assert captured["verified_password"] == "HiddenPromptSecret!42"
    assert "HiddenPromptSecret!42" not in res.output

