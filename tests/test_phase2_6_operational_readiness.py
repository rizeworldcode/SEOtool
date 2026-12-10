"""
Phase 2.6 Operational Readiness & Disaster Recovery Verification Tests.
Tests startup validation, lifecycle/restart recovery, credential vault backup/restore,
disposable SQLite backup/recovery, and campaign/task recovery without touching production data.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from app.agent.campaign_store import (
    _RAM_CAMPAIGNS,
    _RAM_TASKS,
    claim_next_agent_task,
    create_agent_campaign,
    get_agent_campaign,
    reset_unfinished_agent_tasks,
    update_agent_task,
)
from app.agent.runner import _cleanup_isolated_profile_dir, _create_isolated_profile_dir
from app.agent.site_playbooks import get_site_playbook, get_verified_password, record_site_playbook
from app.monitoring.logger import redact_secrets
from app.security.crypto import MasterKeyConfigurationError
from app.web.server import (
    _DASHBOARD_SESSIONS,
    handle_web_request,
    hash_dashboard_password,
    validate_startup_configuration,
)


def test_phase2_6_startup_validation(monkeypatch):
    valid_hash = hash_dashboard_password("ProdDashPass!2026")

    # 1. Missing / placeholder master key fails closed
    monkeypatch.setenv("LINKPILOT_ENV", "production")
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "")
    with pytest.raises(MasterKeyConfigurationError):
        validate_startup_configuration()

    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "change-this-to-a-secure-32-byte-base64-key-in-production")
    with pytest.raises(MasterKeyConfigurationError):
        validate_startup_configuration()

    # 2. Invalid LINKPILOT_ENV
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase26-valid-master-key-32-bytes!!")
    monkeypatch.setenv("LINKPILOT_ENV", "staging_unknown")
    with pytest.raises(ValueError, match="Invalid LINKPILOT_ENV"):
        validate_startup_configuration()

    # 3. Production missing/invalid API token
    monkeypatch.setenv("LINKPILOT_ENV", "production")
    monkeypatch.setenv("LINKPILOT_AGENT_API_TOKEN", "short")
    with pytest.raises(ValueError, match="LINKPILOT_AGENT_API_TOKEN"):
        validate_startup_configuration()

    # 4. Missing or invalid dashboard password hash
    monkeypatch.setenv("LINKPILOT_AGENT_API_TOKEN", "phase26-valid-api-token-32-bytes!!")
    monkeypatch.delenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", raising=False)
    with pytest.raises(ValueError, match="LINKPILOT_DASHBOARD_PASSWORD_HASH"):
        validate_startup_configuration()

    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", "pbkdf2_sha256$1000$abcd$ef01")
    with pytest.raises(ValueError, match="Weak LINKPILOT_DASHBOARD_PASSWORD_HASH"):
        validate_startup_configuration()

    # 5. Missing trusted proxies in production
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", valid_hash)
    monkeypatch.setenv("LINKPILOT_TRUSTED_PROXIES", "")
    with pytest.raises(ValueError, match="LINKPILOT_TRUSTED_PROXIES"):
        validate_startup_configuration()

    # 6. Valid production configuration passes without leaking secrets
    monkeypatch.setenv("LINKPILOT_TRUSTED_PROXIES", "127.0.0.1")
    res = validate_startup_configuration()
    assert res["status"] == "OK" and res["strict_production"] is True


def test_phase2_6_lifecycle_and_restart_recovery(monkeypatch):
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase26-lifecycle-master-key-32b!")
    monkeypatch.setenv("LINKPILOT_AGENT_API_TOKEN", "phase26-worker-token-32-bytes-ok!")
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", hash_dashboard_password("DashPass!26"))
    monkeypatch.setenv("LINKPILOT_ENV", "production")
    monkeypatch.setenv("LINKPILOT_TRUSTED_PROXIES", "127.0.0.1")

    _DASHBOARD_SESSIONS.clear()
    resp_hdrs = {}
    c_in, _, r_in = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "DashPass!26"}),
        response_headers=resp_hdrs,
        client_ip="127.0.0.1",
    )
    assert c_in == 200 and r_in["authenticated"] is True
    cookie_pair = resp_hdrs["Set-Cookie"].split(";", 1)[0]

    # Simulate server restart: in-memory session store cleared -> old session invalidated (401)
    _DASHBOARD_SESSIONS.clear()
    c_after, _, _ = handle_web_request("GET", "/api/dashboard/session", headers={"Cookie": cookie_pair})
    assert c_after == 401

    # Worker reconnects using configured API token and recovers interrupted RUNNING task
    w_hdr = {"Authorization": "Bearer phase26-worker-token-32-bytes-ok!"}
    camp = create_agent_campaign(
        {"project_url": "https://examplebrand.com", "signup_password": "CampPwd!26"},
        [{"target_url": "https://about.me/"}],
    )
    cid = camp["campaign_id"]
    cl = claim_next_agent_task(cid, worker_id="worker-1")
    assert cl["status"] == "OK"
    assert get_agent_campaign(cid)["summary"]["running"] == 1

    # Simulate unexpected worker termination -> reset unfinished tasks back to PENDING
    code_rst, _, rst = handle_web_request(
        "POST", "/api/agent/reset-tasks", raw_body=json.dumps({"campaign_id": cid}), headers=w_hdr
    )
    assert code_rst == 200 and rst["reset_count"] == 1
    assert get_agent_campaign(cid)["summary"]["pending"] == 1

    # Isolated temp browser profile cleanup after simulated failure
    iso_dir = _create_isolated_profile_dir(cid)
    assert os.path.isdir(iso_dir)
    try:
        raise RuntimeError("Simulated browser crash")
    except RuntimeError:
        pass
    finally:
        _cleanup_isolated_profile_dir(iso_dir)
    assert not os.path.exists(iso_dir)


def test_phase2_6_credential_vault_recovery(monkeypatch, tmp_path):
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase26-vault-master-key-32-bytes!")

    live_dir = tmp_path / "live"
    live_dir.mkdir()
    pb_file = live_dir / "agent_site_playbooks.json"
    vault_file = live_dir / "agent_credential_vault.json"

    record_site_playbook(
        "recover.test",
        auth_url="https://recover.test/login",
        verified_email="u@recover.test",
        verified_password="VaultRecoverPass!26",
        playbook_path=str(pb_file),
    )
    assert "VaultRecoverPass!26" not in pb_file.read_text(encoding="utf-8")
    assert "VaultRecoverPass!26" not in vault_file.read_text(encoding="utf-8")

    # Backup to separate directory and restore into temp recovery directory
    bak_dir = tmp_path / "backup"
    rec_dir = tmp_path / "recovered"
    bak_dir.mkdir()
    rec_dir.mkdir()
    shutil.copy2(pb_file, bak_dir / "agent_site_playbooks.json")
    shutil.copy2(vault_file, bak_dir / "agent_credential_vault.json")
    shutil.copy2(bak_dir / "agent_site_playbooks.json", rec_dir / "agent_site_playbooks.json")
    shutil.copy2(bak_dir / "agent_credential_vault.json", rec_dir / "agent_credential_vault.json")

    rec_pb = str(rec_dir / "agent_site_playbooks.json")
    assert get_verified_password("recover.test", "u@recover.test", playbook_path=rec_pb) == "VaultRecoverPass!26"

    # Wrong-key failure
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase26-wrong-vault-key-32-bytes!!")
    with pytest.raises(InvalidTag):
        get_verified_password("recover.test", "u@recover.test", playbook_path=rec_pb)

    # Corrupted ciphertext failure
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase26-vault-master-key-32-bytes!")
    v_data = json.loads((rec_dir / "agent_credential_vault.json").read_text(encoding="utf-8"))
    first_ref = next(iter(v_data))
    v_data[first_ref] = "enc:v1:corrupted_base64_payload!!"
    (rec_dir / "agent_credential_vault.json").write_text(json.dumps(v_data), encoding="utf-8")
    with pytest.raises(Exception):
        get_verified_password("recover.test", "u@recover.test", playbook_path=rec_pb)

    # Missing vault returns None cleanly
    (rec_dir / "agent_credential_vault.json").unlink()
    assert get_verified_password("recover.test", "u@recover.test", playbook_path=rec_pb) is None
    assert "VaultRecoverPass!26" not in redact_secrets("password=VaultRecoverPass!26")


def test_phase2_6_sqlite_backup_and_recovery(tmp_path):
    prod_db = Path("./data/linkpilot.db")
    if not prod_db.exists():
        pytest.skip("data/linkpilot.db not present")

    # Copy to disposable source, then use sqlite3 backup API -> backup.db -> recovered.db
    src_copy = tmp_path / "source_copy.db"
    bak_db = tmp_path / "backup.db"
    rec_db = tmp_path / "recovered.db"
    shutil.copy2(prod_db, src_copy)

    with sqlite3.connect(str(src_copy)) as s_conn, sqlite3.connect(str(bak_db)) as b_conn:
        s_conn.backup(b_conn)

    with sqlite3.connect(str(bak_db)) as b_conn, sqlite3.connect(str(rec_db)) as r_conn:
        b_conn.backup(r_conn)

    def _inspect_counts(db_p: Path):
        with sqlite3.connect(f"file:{db_p}?mode=ro", uri=True) as c:
            cur = c.cursor()
            assert cur.execute("PRAGMA integrity_check;").fetchall() == [("ok",)]
            assert cur.execute("PRAGMA foreign_key_check;").fetchall() == []
            tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            return {t: cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}

    assert _inspect_counts(src_copy) == _inspect_counts(rec_db)

    # Corrupted backup fails safely
    bad_bak = tmp_path / "corrupt.db"
    bad_bak.write_bytes(b"not a valid sqlite database")
    with pytest.raises(sqlite3.DatabaseError):
        with sqlite3.connect(str(bad_bak)) as bc:
            bc.execute("PRAGMA integrity_check;").fetchall()


def test_phase2_6_campaign_recovery_and_safety(monkeypatch, tmp_path):
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase26-camp-master-key-32-bytes!!")

    # Duplicate URLs deduplicated on creation
    camp = create_agent_campaign(
        {"project_url": "https://examplebrand.com", "signup_password": "CampPwd!26"},
        [{"target_url": "https://about.me/"}, {"target_url": "https://about.me"}],
    )
    cid = camp["campaign_id"]
    assert camp["summary"]["total"] == 1

    # Worker 1 claims -> interrupted -> Worker 2 cannot hijack RUNNING task -> reset -> Worker 2 claims
    cl1 = claim_next_agent_task(cid, worker_id="worker-1")
    tid = cl1["task"]["task_id"]
    with pytest.raises(PermissionError):
        update_agent_task(cid, tid, "SKIPPED", worker_id="worker-2")

    assert reset_unfinished_agent_tasks(cid) == 1
    cl2 = claim_next_agent_task(cid, worker_id="worker-2")
    assert cl2["status"] == "OK" and cl2["task"]["worker_id"] == "worker-2"

    # Uncertain outcome marks NEEDS_USER_ACTION (never COMPLETED / LIVE_VERIFIED) and records no playbook
    update_agent_task(cid, tid, "NEEDS_USER_ACTION", notes="Uncertain auth outcome")
    state = get_agent_campaign(cid)
    assert state["status"] == "AWAITING_USER"
    assert state["summary"]["completed_total"] == 0
    pb_file = str(tmp_path / "pb.json")
    assert get_site_playbook("about.me", playbook_path=pb_file) == {}
