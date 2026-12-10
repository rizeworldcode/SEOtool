"""
Phase 2.7 Production Configuration & Pre-Deployment Gate Tests.
Verifies multi-process guard, admin-token distinctness guard, disposable
deployment/restart/rollback dry run, and zero secret exposure.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from app.web.server import (
    _DASHBOARD_LOGIN_FAILS,
    _DASHBOARD_SESSIONS,
    handle_web_request,
    hash_dashboard_password,
    run_web_server,
    validate_startup_configuration,
)


def _set_valid_prod_env(monkeypatch):
    monkeypatch.setenv("LINKPILOT_ENV", "production")
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase27-gate-master-key-32-bytes!!")
    monkeypatch.setenv("LINKPILOT_AGENT_API_TOKEN", "phase27-worker-token-32-bytes-ok!")
    monkeypatch.setenv("LINKPILOT_AGENT_ADMIN_TOKEN", "phase27-admin-token-32-bytes-ok!!")
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", hash_dashboard_password("Phase27Dash!2026"))
    monkeypatch.setenv("LINKPILOT_TRUSTED_PROXIES", "127.0.0.1")
    for wk in ("WEB_CONCURRENCY", "WORKERS", "UVICORN_WORKERS", "GUNICORN_WORKERS"):
        monkeypatch.delenv(wk, raising=False)


def test_phase2_7_multiprocess_and_admin_token_guards(monkeypatch):
    _set_valid_prod_env(monkeypatch)
    assert validate_startup_configuration()["status"] == "OK"

    # Multi-process worker configurations MUST be rejected in production
    for wk_var in ("WEB_CONCURRENCY", "WORKERS", "UVICORN_WORKERS", "GUNICORN_WORKERS"):
        monkeypatch.setenv(wk_var, "2")
        with pytest.raises(ValueError, match="Unsupported multi-process configuration"):
            validate_startup_configuration()
        monkeypatch.delenv(wk_var, raising=False)

    monkeypatch.setenv("WEB_CONCURRENCY", "1")
    assert validate_startup_configuration()["status"] == "OK"
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)

    # Admin token identical to worker token MUST be rejected
    monkeypatch.setenv("LINKPILOT_AGENT_ADMIN_TOKEN", "phase27-worker-token-32-bytes-ok!")
    with pytest.raises(ValueError, match="distinct"):
        validate_startup_configuration()

    # Weak admin token MUST be rejected
    monkeypatch.setenv("LINKPILOT_AGENT_ADMIN_TOKEN", "short")
    with pytest.raises(ValueError, match="LINKPILOT_AGENT_ADMIN_TOKEN"):
        validate_startup_configuration()


def test_phase2_7_disposable_deployment_and_rollback_dry_run(monkeypatch, tmp_path):
    _DASHBOARD_SESSIONS.clear()
    _DASHBOARD_LOGIN_FAILS.clear()

    # 1. Invalid config -> run_web_server fails closed before binding
    monkeypatch.setenv("LINKPILOT_ENV", "production")
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "change-this-to-a-secure-32-byte-base64-key-in-production")
    with pytest.raises(Exception):
        run_web_server(host="127.0.0.1", port=0, db_path=str(tmp_path / "none.db"))

    # 2. Valid disposable production environment
    _set_valid_prod_env(monkeypatch)
    cfg = validate_startup_configuration()
    assert cfg["status"] == "OK"
    for secret in ("phase27-gate-master-key-32-bytes!!", "phase27-worker-token-32-bytes-ok!", "phase27-admin-token-32-bytes-ok!!", "Phase27Dash!2026"):
        assert secret not in json.dumps(cfg)

    # 3. Unauthenticated -> 401
    c401, _, _ = handle_web_request("GET", "/api/agent/campaigns/latest")
    assert c401 == 401

    # 4. Dashboard login -> Secure HttpOnly SameSite=Strict cookie + CSRF
    resp_hdrs = {}
    c_in, _, r_in = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "Phase27Dash!2026"}),
        response_headers=resp_hdrs,
        client_ip="127.0.0.1",
    )
    assert c_in == 200 and r_in["authenticated"] is True
    assert "Secure" in resp_hdrs["Set-Cookie"]
    assert "HttpOnly" in resp_hdrs["Set-Cookie"]
    assert "SameSite=Strict" in resp_hdrs["Set-Cookie"]
    cookie_pair = resp_hdrs["Set-Cookie"].split(";", 1)[0]
    dash_hdr = {"Cookie": cookie_pair, "X-CSRF-Token": r_in["csrf_token"]}

    # 5. Dashboard creates campaign, cannot claim worker task (403)
    c_camp, _, camp = handle_web_request(
        "POST",
        "/api/agent/campaigns",
        raw_body=json.dumps({"project_url": "https://example.com", "fetch_live": False, "targets": [{"target_url": "https://about.me/"}]}),
        headers=dash_hdr,
    )
    assert c_camp == 200
    cid = camp["campaign_id"]

    c_dash_claim, _, _ = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": cid, "worker_id": "w1"}), headers=dash_hdr
    )
    assert c_dash_claim == 403

    # 6. Worker claims task, worker-2 blocked (403), admin override succeeds (200)
    w_hdr = {"Authorization": "Bearer phase27-worker-token-32-bytes-ok!"}
    c_w1, _, cl = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": cid, "worker_id": "worker-1"}), headers=w_hdr
    )
    assert c_w1 == 200
    tid = cl["task"]["task_id"]

    c_w2, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({"campaign_id": cid, "task_id": tid, "worker_id": "worker-2", "admin_override": True, "status": "SKIPPED"}),
        headers=w_hdr,
    )
    assert c_w2 == 403

    adm_hdr = {**w_hdr, "X-Admin-Token": "phase27-admin-token-32-bytes-ok!!"}
    c_adm, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({"campaign_id": cid, "task_id": tid, "worker_id": "worker-2", "status": "SKIPPED"}),
        headers=adm_hdr,
    )
    assert c_adm == 200

    # 7. Simulated restart invalidates dashboard session
    _DASHBOARD_SESSIONS.clear()
    c_post_restart, _, _ = handle_web_request("GET", f"/api/agent/campaigns/{cid}", headers={"Cookie": cookie_pair})
    assert c_post_restart == 401

    # 8. Disposable SQLite backup & rollback dry run
    prod_db = Path("./data/linkpilot.db")
    if prod_db.exists():
        disp_db = tmp_path / "disp.db"
        bak_db = tmp_path / "disp.bak.db"
        rollback_db = tmp_path / "disp.rollback.db"
        shutil.copy2(prod_db, disp_db)
        with sqlite3.connect(str(disp_db)) as s, sqlite3.connect(str(bak_db)) as b:
            s.backup(b)
        with sqlite3.connect(str(bak_db)) as b, sqlite3.connect(str(rollback_db)) as r:
            b.backup(r)
        with sqlite3.connect(f"file:{rollback_db}?mode=ro", uri=True) as rc:
            assert rc.execute("PRAGMA integrity_check;").fetchall() == [("ok",)]
