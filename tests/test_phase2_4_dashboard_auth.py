"""
Phase 2.4 Secure Dashboard Authentication & Session Management Tests.
Covers all 20 required security scenarios: login, PBKDF2/digest verification,
cookie attributes, expiration, forgery, revocation, logout, CSRF, rate limiting,
permission boundaries, privilege escalation prevention, and redaction.
"""

from __future__ import annotations

import hashlib
import json
import time

from app.monitoring.logger import redact_secrets
from app.web.server import (
    _DASHBOARD_LOGIN_FAILS,
    _DASHBOARD_SESSIONS,
    handle_web_request,
    hash_dashboard_password,
)


def test_phase2_4_dashboard_auth_20_scenarios(monkeypatch):
    _DASHBOARD_SESSIONS.clear()
    _DASHBOARD_LOGIN_FAILS.clear()

    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase24-master-key-32-bytes-ok!")
    monkeypatch.setenv("LINKPILOT_AGENT_API_TOKEN", "phase24-worker-token-only-123")
    monkeypatch.setenv("LINKPILOT_AGENT_ADMIN_TOKEN", "phase24-admin-token-only-999")
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", hash_dashboard_password("DashSecret!2026"))
    monkeypatch.delenv("LINKPILOT_DASHBOARD_PASSWORD", raising=False)
    monkeypatch.setenv("LINKPILOT_ENV", "production")

    # Verify worker/admin/dashboard secrets are never exposed in DASHBOARD_HTML
    code_html, _, html = handle_web_request("GET", "/", db_path="./data/linkpilot.db")
    assert code_html == 200
    for sec in ("phase24-worker-token-only-123", "phase24-admin-token-only-999", "DashSecret!2026"):
        assert sec not in html

    # 2. Invalid dashboard password -> 401
    c_bad, _, r_bad = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "WrongPassword"}),
        client_ip="10.0.0.1",
    )
    assert c_bad == 401
    assert r_bad["status"] == "FAILED"

    # 1 & 3. Valid dashboard login + Cookie attributes (HttpOnly, Secure, SameSite=Strict, Path=/)
    resp_hdrs = {}
    c_ok, _, r_ok = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "DashSecret!2026"}),
        headers={"X-Forwarded-Proto": "https"},
        response_headers=resp_hdrs,
        client_ip="10.0.0.1",
    )
    assert c_ok == 200
    assert r_ok["authenticated"] is True
    csrf_tok = r_ok["csrf_token"]
    set_cookie = resp_hdrs["Set-Cookie"]
    assert "lp_dash_session=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=Strict" in set_cookie
    assert "Path=/" in set_cookie
    assert "Secure" in set_cookie
    cookie_pair = set_cookie.split(";", 1)[0]
    sid = cookie_pair.split("=", 1)[1].rsplit(".", 1)[0]

    # Also verify explicit 600k PBKDF2-SHA256 hashed dashboard password verification
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", hash_dashboard_password("HashedDash!99"))
    c_pbk, _, r_pbk = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "HashedDash!99"}),
        client_ip="10.0.0.2",
    )
    assert c_pbk == 200 and r_pbk["authenticated"] is True
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", hash_dashboard_password("DashSecret!2026"))

    # 8 & 9. CSRF missing / invalid -> 403
    dash_hdr_no_csrf = {"Cookie": cookie_pair}
    c_nocsrf, _, _ = handle_web_request(
        "POST",
        "/api/agent/autofill-project",
        raw_body=json.dumps({"project_url": "https://example.com", "fetch_live": False}),
        headers=dash_hdr_no_csrf,
    )
    assert c_nocsrf == 403

    dash_hdr_bad_csrf = {"Cookie": cookie_pair, "X-CSRF-Token": "forged-csrf"}
    c_badcsrf, _, _ = handle_web_request(
        "POST",
        "/api/agent/autofill-project",
        raw_body=json.dumps({"project_url": "https://example.com", "fetch_live": False}),
        headers=dash_hdr_bad_csrf,
    )
    assert c_badcsrf == 403

    # 10 & 12. CSRF valid + Dashboard permission boundaries (autofill, campaigns, campaigns/{id}, update-task)
    dash_hdr = {"Cookie": cookie_pair, "X-CSRF-Token": csrf_tok}
    c_af, _, af = handle_web_request(
        "POST",
        "/api/agent/autofill-project",
        raw_body=json.dumps({"project_url": "https://example.com", "fetch_live": False}),
        headers=dash_hdr,
    )
    assert c_af == 200 and af["project_kit"]["signup_password"] == "********"

    c_camp, _, camp = handle_web_request(
        "POST",
        "/api/agent/campaigns",
        raw_body=json.dumps({
            "project_url": "https://example.com",
            "fetch_live": False,
            "targets": [{"target_url": "https://about.me/"}],
        }),
        headers=dash_hdr,
    )
    assert c_camp == 200
    cid = camp["campaign_id"]

    c_get, _, got = handle_web_request("GET", f"/api/agent/campaigns/{cid}", headers={"Cookie": cookie_pair})
    assert c_get == 200 and got["campaign_id"] == cid

    # 14. Dashboard session CANNOT claim worker tasks (/api/agent/next-task -> 403)
    c_claim_dash, _, _ = handle_web_request(
        "POST",
        "/api/agent/next-task",
        raw_body=json.dumps({"campaign_id": cid, "worker_id": "forged-worker"}),
        headers=dash_hdr,
    )
    assert c_claim_dash == 403

    # 18. Existing worker API authentication remains functional
    w_hdr = {"Authorization": "Bearer phase24-worker-token-only-123"}
    c_claim_w, _, cl = handle_web_request(
        "POST",
        "/api/agent/next-task",
        raw_body=json.dumps({"campaign_id": cid, "worker_id": "worker-1"}),
        headers=w_hdr,
    )
    assert c_claim_w == 200
    tid = cl["task"]["task_id"]

    # 15, 16, 17. Dashboard session CANNOT use admin_override, body role escalation, forged headers, or impersonate worker
    c_imp, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({"campaign_id": cid, "task_id": tid, "worker_id": "worker-1", "status": "SKIPPED"}),
        headers=dash_hdr,
    )
    assert c_imp == 403

    c_adm_dash, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({"campaign_id": cid, "task_id": tid, "role": "admin", "admin_override": True, "status": "SKIPPED"}),
        headers={**dash_hdr, "X-Role": "admin"},
    )
    assert c_adm_dash == 403

    # 13 & 19. Worker token cannot use admin privileges; real Admin token succeeds
    c_w_adm, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({"campaign_id": cid, "task_id": tid, "worker_id": "worker-2", "admin_override": True, "status": "SKIPPED"}),
        headers=w_hdr,
    )
    assert c_w_adm == 403

    adm_hdr = {**w_hdr, "X-Admin-Token": "phase24-admin-token-only-999"}
    c_adm_ok, _, _ = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({"campaign_id": cid, "task_id": tid, "worker_id": "worker-2", "status": "SKIPPED"}),
        headers=adm_hdr,
    )
    assert c_adm_ok == 200

    # 5. Forged session -> 401
    c_forged, _, _ = handle_web_request(
        "GET",
        f"/api/agent/campaigns/{cid}",
        headers={"Cookie": f"lp_dash_session={sid}.deadbeef"},
    )
    assert c_forged == 401

    # 4. Expired session -> 401
    _DASHBOARD_SESSIONS[sid]["expires_at"] = time.time() - 10
    c_exp, _, _ = handle_web_request("GET", f"/api/agent/campaigns/{cid}", headers={"Cookie": cookie_pair})
    assert c_exp == 401
    _DASHBOARD_SESSIONS[sid]["expires_at"] = time.time() + 300

    # 6 & 7. Logout revokes session and clears cookie -> subsequent use returns 401
    out_hdrs = {}
    c_out, _, r_out = handle_web_request(
        "POST",
        "/api/dashboard/logout",
        headers=dash_hdr,
        response_headers=out_hdrs,
    )
    assert c_out == 200 and r_out["authenticated"] is False
    assert "Max-Age=0" in out_hdrs["Set-Cookie"]

    c_rev, _, _ = handle_web_request("GET", f"/api/agent/campaigns/{cid}", headers={"Cookie": cookie_pair})
    assert c_rev == 401

    # 11. Login rate limiting -> 429 after 5 failed attempts
    rl_ip = "10.9.9.9"
    for _ in range(5):
        c_f, _, _ = handle_web_request(
            "POST",
            "/api/dashboard/login",
            raw_body=json.dumps({"password": "bad"}),
            client_ip=rl_ip,
        )
        assert c_f == 401
    rl_hdrs = {}
    c_rl, _, _ = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "DashSecret!2026"}),
        response_headers=rl_hdrs,
        client_ip=rl_ip,
    )
    assert c_rl == 429
    assert rl_hdrs.get("Retry-After") == "60"

    # 20. Secret & cookie redaction
    raw_log = (
        f"Cookie: {cookie_pair} X-CSRF-Token: {csrf_tok} "
        "LINKPILOT_DASHBOARD_PASSWORD=DashSecret!2026 "
        '{"lp_dash_session": "abc.def", "csrf_token": "csrf_123"}'
    )
    red = redact_secrets(raw_log)
    for sec in (cookie_pair.split("=", 1)[1], csrf_tok, "DashSecret!2026", "abc.def", "csrf_123"):
        assert sec not in red
