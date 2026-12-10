"""
Phase 2.5 Security Hardening & Deployment Readiness Tests.
Covers PBKDF2 600k work factor, production plaintext rejection, trusted proxy
verification, session fixation/concurrency, and browser profile isolation.
"""

from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.agent.runner import _cleanup_isolated_profile_dir, _create_isolated_profile_dir
from app.web.server import (
    _DASHBOARD_LOGIN_FAILS,
    _DASHBOARD_SESSIONS,
    _validate_dashboard_session,
    handle_web_request,
    hash_dashboard_password,
)


def test_phase2_5_password_hash_and_production_rejection(monkeypatch):
    _DASHBOARD_SESSIONS.clear()
    _DASHBOARD_LOGIN_FAILS.clear()

    h1 = hash_dashboard_password("StrongDash!2026")
    h2 = hash_dashboard_password("StrongDash!2026")
    assert h1 != h2
    assert h1.startswith("pbkdf2_sha256$600000$")

    with pytest.raises(ValueError):
        hash_dashboard_password("StrongDash!2026", iterations=100_000)

    # Production MUST reject direct plaintext LINKPILOT_DASHBOARD_PASSWORD
    monkeypatch.setenv("LINKPILOT_ENV", "production")
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD", "PlaintextProd!99")
    monkeypatch.delenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", raising=False)
    c_plain, _, _ = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "PlaintextProd!99"}),
        client_ip="10.1.1.1",
    )
    assert c_plain == 401

    # Production MUST reject weak PBKDF2 (< 600,000 iterations)
    weak_salt = os.urandom(16)
    weak_hex = hashlib.pbkdf2_hmac("sha256", b"WeakIter!99", weak_salt, 100_000).hex()
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", f"pbkdf2_sha256$100000${weak_salt.hex()}${weak_hex}")
    c_weak, _, _ = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "WeakIter!99"}),
        client_ip="10.1.1.2",
    )
    assert c_weak == 401

    # Production ACCEPTS 600k PBKDF2 hash and always sets Secure cookie
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", h1)
    resp_hdrs = {}
    c_ok, _, r_ok = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "StrongDash!2026"}),
        response_headers=resp_hdrs,
        client_ip="10.1.1.3",
    )
    assert c_ok == 200 and r_ok["authenticated"] is True
    assert "Secure" in resp_hdrs["Set-Cookie"]


def test_phase2_5_trusted_proxy_and_session_fixation(monkeypatch):
    _DASHBOARD_SESSIONS.clear()
    _DASHBOARD_LOGIN_FAILS.clear()

    monkeypatch.setenv("LINKPILOT_ENV", "development")
    monkeypatch.setenv("LINKPILOT_DASHBOARD_PASSWORD", "DevDash!2026")
    monkeypatch.delenv("LINKPILOT_DASHBOARD_PASSWORD_HASH", raising=False)
    monkeypatch.setenv("LINKPILOT_TRUSTED_PROXIES", "")

    # Untrusted client spoofing X-Forwarded-Proto: https in dev must NOT get Secure
    resp_untrusted = {}
    c1, _, _ = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "DevDash!2026"}),
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.5"},
        response_headers=resp_untrusted,
        client_ip="198.51.100.10",
    )
    assert c1 == 200
    assert "Secure" not in resp_untrusted["Set-Cookie"]
    old_cookie = resp_untrusted["Set-Cookie"].split(";", 1)[0]

    # Session fixation: logging in with existing cookie revokes old session ID
    resp_new = {}
    c2, _, _ = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "DevDash!2026"}),
        headers={"Cookie": old_cookie},
        response_headers=resp_new,
        client_ip="198.51.100.10",
    )
    assert c2 == 200
    assert _validate_dashboard_session({"Cookie": old_cookie}) is None
    new_cookie = resp_new["Set-Cookie"].split(";", 1)[0]
    assert _validate_dashboard_session({"Cookie": new_cookie}) is not None

    # Concurrent session validation is thread-safe
    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(lambda _: _validate_dashboard_session({"Cookie": new_cookie}) is not None, range(18)))
    assert all(results)

    # Trusted proxy honors X-Forwarded-Proto & X-Forwarded-For
    monkeypatch.setenv("LINKPILOT_TRUSTED_PROXIES", "127.0.0.1")
    resp_trusted = {}
    c3, _, _ = handle_web_request(
        "POST",
        "/api/dashboard/login",
        raw_body=json.dumps({"password": "DevDash!2026"}),
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.77"},
        response_headers=resp_trusted,
        client_ip="127.0.0.1",
    )
    assert c3 == 200
    assert "Secure" in resp_trusted["Set-Cookie"]


def test_phase2_5_browser_profile_isolation_and_storage_separation():
    pw_mod = pytest.importorskip("playwright.sync_api")

    p1 = _create_isolated_profile_dir("camp_alpha")
    p2 = _create_isolated_profile_dir("camp_beta")
    assert p1 != p2
    assert os.path.isdir(p1) and os.path.isdir(p2)

    # Cleanup removes temp isolated profiles but NEVER deletes ./data/agent_browser_profile
    _cleanup_isolated_profile_dir("./data/agent_browser_profile")
    assert os.path.exists("./data/agent_browser_profile")
    _cleanup_isolated_profile_dir(p1)
    _cleanup_isolated_profile_dir(p2)
    assert not os.path.exists(p1) and not os.path.exists(p2)

    # Separate contexts in Chromium do not share cookies, localStorage, or sessionStorage
    chrome_bin = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    with pw_mod.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome_bin, headless=True)
        ctx_a = browser.new_context()
        ctx_b = browser.new_context()
        try:
            for ctx in (ctx_a, ctx_b):
                ctx.route("http://iso.test/**", lambda r: r.fulfill(status=200, content_type="text/html", body="<html><body>OK</body></html>"))
            pa = ctx_a.new_page()
            pa.goto("http://iso.test/")
            pa.evaluate("() => { document.cookie = 'auth=ctxA; path=/'; localStorage.setItem('tok', 'A'); sessionStorage.setItem('s', 'A'); }")

            pb = ctx_b.new_page()
            pb.goto("http://iso.test/")
            state_b = pb.evaluate("() => ({ c: document.cookie, ls: localStorage.getItem('tok'), ss: sessionStorage.getItem('s') })")
            assert state_b == {"c": "", "ls": None, "ss": None}
        finally:
            ctx_a.close()
            ctx_b.close()
            browser.close()
