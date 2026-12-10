"""
Phase 2.3 Local Browser Integration & End-to-End Authentication Verification.
Runs real Playwright Chromium (system Chrome / Chromium) against an isolated
local HTTP server on 127.0.0.1 with temporary browser profiles and temporary playbooks.
Zero external websites, zero live campaigns, zero production data mutations.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List

import pytest

from app.agent.dom_planner import (
    classify_auth_screen,
    classify_login_error,
    detect_human_verification_gate,
    plan_form_actions,
    verify_login_outcome,
)
from app.agent.runner import (
    DOM_EXTRACTION_JS,
    _execute_single_task_playwright,
    _navigate_resilient_with_status,
)
from app.agent.site_playbooks import get_site_playbook, get_verified_password


def _build_local_auth_server():
    hits: Dict[str, int] = {}

    routes: Dict[str, tuple[int, str]] = {
        "/login": (
            200,
            """
            <html><head><title>Log In</title></head><body>
            <h1>Sign In</h1>
            <form action="/login-submit" method="post">
              <input id="em" type="email" name="email" autocomplete="email" required />
              <input id="pw" type="password" name="password" autocomplete="current-password" required />
              <button id="go" type="submit">Log In</button>
            </form>
            </body></html>
            """,
        ),
        "/dashboard": (
            200,
            """
            <html><head><title>Member Dashboard</title></head><body>
            <nav><a id="prof" href="/account/profile">Edit Profile</a><button id="logout">Log Out</button></nav>
            <h1>Welcome Back</h1>
            </body></html>
            """,
        ),
        "/login-wrong-pwd": (
            200,
            """
            <html><head><title>Log In</title></head><body>
            <h1>Log In</h1>
            <div role="alert">Invalid email or password.</div>
            <form><input id="em" type="email" /><input id="pw" type="password" /><button type="submit">Log In</button></form>
            </body></html>
            """,
        ),
        "/login-bad-email": (
            200,
            """
            <html><head><title>Log In</title></head><body>
            <div aria-live="assertive">Please enter a valid email address.</div>
            <form><input id="em" type="email" /><input id="pw" type="password" /><button type="submit">Log In</button></form>
            </body></html>
            """,
        ),
        "/login-locked": (
            200,
            """
            <html><head><title>Account Locked</title></head><body>
            <div role="alert">Your account is locked due to too many failed login attempts.</div>
            <form><input id="em" type="email" /><input id="pw" type="password" /><button type="submit">Log In</button></form>
            </body></html>
            """,
        ),
        "/forbidden": (200, ""),  # overridden in handler to 403
        "/rate-limited": (200, ""),  # overridden in handler to 429
        "/forgot-password": (
            200,
            """
            <html><head><title>Forgot Password</title></head><body>
            <h1>Reset your password</h1>
            <form><input id="em" type="email" /><button type="submit">Send Reset Link</button></form>
            </body></html>
            """,
        ),
        "/verify-pending": (
            200,
            """
            <html><head><title>Verify Your Email</title></head><body>
            <h1>Check your inbox</h1><p>We sent a verification link to your email.</p>
            <form><input id="resend" type="email" /><button type="submit">Resend</button></form>
            </body></html>
            """,
        ),
        "/otp": (
            200,
            """
            <html><head><title>OTP Verification</title></head><body>
            <h1>Enter verification code</h1>
            <input id="otp" type="text" autocomplete="one-time-code" name="otp" />
            <button id="vbtn" type="button" onclick="if(document.getElementById('otp').value==='492817'){window.location='/dashboard';}">Verify</button>
            </body></html>
            """,
        ),
        "/passkey": (
            200,
            """
            <html><head><title>Sign In</title></head><body>
            <h1>Sign in with a passkey</h1>
            <button id="pk" type="button">Use your passkey</button>
            </body></html>
            """,
        ),
        "/captcha": (
            200,
            """
            <html><head><title>Register</title></head><body>
            <form><div class="g-recaptcha" style="width:300px;height:75px;">reCAPTCHA</div><button type="submit">Submit</button></form>
            </body></html>
            """,
        ),
        "/signup-step1": (
            200,
            """
            <html><head><title>Create Account</title></head><body>
            <h1>Step 1</h1>
            <form action="/signup-step2" method="get">
              <input id="em" type="email" name="email" autocomplete="email" required />
              <button id="next" type="submit">Continue</button>
            </form>
            </body></html>
            """,
        ),
        "/signup-step2": (
            200,
            """
            <html><head><title>Create Account - Step 2</title></head><body>
            <h1>Step 2</h1>
            <form action="/dashboard" method="get">
              <input id="pw1" type="password" autocomplete="new-password" required />
              <input id="pw2" type="password" name="confirm_password" required />
              <button id="su" type="submit">Create Account</button>
            </form>
            </body></html>
            """,
        ),
        "/signup-radio-combo": (
            200,
            """
            <html><head><title>Register</title></head><body>
            <form>
              <input id="em" type="email" required />
              <input id="pw" type="password" autocomplete="new-password" required />
              <input id="r_biz" type="radio" name="acct_type" value="business" /><label for="r_biz">Business</label>
              <input id="r_per" type="radio" name="acct_type" value="personal" /><label for="r_per">Personal</label>
              <div id="cb_cat" role="combobox" aria-controls="lb_cat" aria-label="Category" tabindex="0">Select Category</div>
              <div id="lb_cat" role="listbox"><div role="option" data-value="tech">Technology & SaaS</div></div>
              <button id="su" type="submit">Sign Up</button>
            </form>
            </body></html>
            """,
        ),
        "/shadow-login": (
            200,
            """
            <html><head><title>Shadow DOM Login</title></head><body>
            <div id="host"></div>
            <script>
              const s = document.getElementById('host').attachShadow({mode: 'open'});
              s.innerHTML = '<form><input id="sh_em" type="email" autocomplete="email"><input id="sh_pw" type="password" autocomplete="current-password"><button id="sh_go" type="submit">Log In</button></form>';
            </script>
            </body></html>
            """,
        ),
        "/signup-optional": (
            200,
            """
            <html><head><title>Register</title></head><body>
            <form>
              <input id="em" type="email" required />
              <input id="pw" type="password" autocomplete="new-password" required />
              <input id="dob" type="date" name="birthday" />
              <input id="ph" type="tel" name="phone" />
              <input id="addr" type="text" name="street_address" />
              <input id="age" type="number" name="age" />
              <button id="su" type="submit">Sign Up</button>
            </form>
            </body></html>
            """,
        ),
        "/signup-consent": (
            200,
            """
            <html><head><title>Register</title></head><body>
            <form>
              <input id="em" type="email" required />
              <input id="pw" type="password" autocomplete="new-password" required />
              <input id="tc" type="checkbox" name="terms" required /><label for="tc">I agree to terms</label>
              <input id="mkt" type="checkbox" name="marketing" /><label for="mkt">Send marketing emails</label>
              <button id="su" type="submit">Sign Up</button>
            </form>
            </body></html>
            """,
        ),
        "/oauth-login": (
            200,
            """
            <html><head><title>Sign In</title></head><body>
            <button id="goog" type="button">Continue with Google</button>
            <button id="em_btn" type="button">Sign in with email</button>
            </body></html>
            """,
        ),
        "/ajax-login": (
            200,
            """
            <html><head><title>AJAX Login</title></head><body>
            <div id="app">
              <div id="msg"></div>
              <form id="f" onsubmit="event.preventDefault(); const p=document.getElementById('pw').value; if(p==='ValidUserPass!2026'){document.getElementById('app').innerHTML='<nav><button id=lo>Log Out</button><a href=/dashboard>Dashboard</a></nav><h1>Authenticated</h1>';}else{document.getElementById('msg').innerHTML='<div role=alert>Incorrect password</div>';}">
                <input id="em" type="email" autocomplete="email" />
                <input id="pw" type="password" autocomplete="current-password" />
                <button id="go" type="submit">Log In</button>
              </form>
            </div>
            </body></html>
            """,
        ),
        "/ambiguous-login": (
            200,
            """
            <html><head><title>Log In</title></head><body>
            <form action="/home-ambiguous" method="get">
              <input id="em" type="email" autocomplete="email" />
              <input id="pw" type="password" autocomplete="current-password" />
              <button id="go" type="submit">Log In</button>
            </form>
            </body></html>
            """,
        ),
        "/home-ambiguous": (
            200,
            """
            <html><head><title>Home</title></head><body>
            <h1>Welcome</h1>
            <a href="/login">Log In</a>
            </body></html>
            """,
        ),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            hits[path] = hits.get(path, 0) + 1
            if path == "/forbidden":
                body = b"<html><head><title>403 Forbidden</title></head><body><h1>Access Denied</h1></body></html>"
                self.send_response(403)
            elif path == "/rate-limited":
                body = b"<html><head><title>429 Too Many Requests</title></head><body><p>Rate limit exceeded. Try again later.</p></body></html>"
                self.send_response(429)
                self.send_header("Retry-After", "60")
            elif path in routes:
                code, html = routes[path]
                body = html.encode("utf-8")
                self.send_response(code)
            else:
                body = b"<html><body>Not Found</body></html>"
                self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            hits[path] = hits.get(path, 0) + 1
            if path == "/login-submit":
                self.send_response(302)
                self.send_header("Location", "/dashboard")
                self.end_headers()
                return
            self.do_GET()

        def log_message(self, *_args):
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, hits


def test_phase2_3_real_chromium_20_scenarios(tmp_path, monkeypatch):
    pw_mod = pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase23-e2e-master-key-32-bytes-ok!")

    srv, hits = _build_local_auth_server()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    pb_file = str(tmp_path / "playbooks.json")
    profile_dir = str(tmp_path / "chrome_profile")

    kit: Dict[str, Any] = {
        "project_url": "https://examplebrand.com/",
        "domain_name": "examplebrand.com",
        "brand_name": "ExampleBrand",
        "username": "examplebrand",
        "contact_email": "owner@examplebrand.com",
        "signup_password": "ValidUserPass!2026",
        "category": "Technology & SaaS",
        "anchor_keywords": ["SaaS"],
        "authorize_terms_consent": True,
    }

    try:
        chrome_bin = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        with pw_mod.sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chrome_bin, headless=True)
            ctx = browser.new_context(viewport={"width": 1320, "height": 860})

            base = "http://local.test"
            route_map: Dict[str, tuple[int, str, Dict[str, str]]] = {
                "/login": (
                    200,
                    """
                    <html><head><title>Log In</title></head><body>
                    <h1>Sign In</h1>
                    <form action="/login-submit" method="post">
                      <input id="em" type="email" name="email" autocomplete="email" required />
                      <input id="pw" type="password" name="password" autocomplete="current-password" required />
                      <button id="go" type="submit">Log In</button>
                    </form>
                    </body></html>
                    """,
                    {},
                ),
                "/dashboard": (
                    200,
                    """
                    <html><head><title>Member Dashboard</title></head><body>
                    <nav><a id="prof" href="/account/profile">Edit Profile</a><button id="logout">Log Out</button></nav>
                    <h1>Welcome Back</h1>
                    </body></html>
                    """,
                    {},
                ),
                "/login-wrong-pwd": (
                    200,
                    """
                    <html><head><title>Log In</title></head><body>
                    <h1>Log In</h1>
                    <div role="alert">Invalid email or password.</div>
                    <form><input id="em" type="email" /><input id="pw" type="password" /><button type="submit">Log In</button></form>
                    </body></html>
                    """,
                    {},
                ),
                "/login-bad-email": (
                    200,
                    """
                    <html><head><title>Log In</title></head><body>
                    <div aria-live="assertive">Please enter a valid email address.</div>
                    <form><input id="em" type="email" /><input id="pw" type="password" /><button type="submit">Log In</button></form>
                    </body></html>
                    """,
                    {},
                ),
                "/login-locked": (
                    200,
                    """
                    <html><head><title>Account Locked</title></head><body>
                    <div role="alert">Your account is locked due to too many failed login attempts.</div>
                    <form><input id="em" type="email" /><input id="pw" type="password" /><button type="submit">Log In</button></form>
                    </body></html>
                    """,
                    {},
                ),
                "/forbidden": (
                    403,
                    "<html><head><title>403 Forbidden</title></head><body><h1>Access Denied</h1></body></html>",
                    {},
                ),
                "/rate-limited": (
                    429,
                    "<html><head><title>429 Too Many Requests</title></head><body><p>Rate limit exceeded. Try again later.</p></body></html>",
                    {"Retry-After": "60"},
                ),
                "/forgot-password": (
                    200,
                    """
                    <html><head><title>Forgot Password</title></head><body>
                    <h1>Reset your password</h1>
                    <form><input id="em" type="email" /><button type="submit">Send Reset Link</button></form>
                    </body></html>
                    """,
                    {},
                ),
                "/verify-pending": (
                    200,
                    """
                    <html><head><title>Verify Your Email</title></head><body>
                    <h1>Check your inbox</h1><p>We sent a verification link to your email.</p>
                    <form><input id="resend" type="email" /><button type="submit">Resend</button></form>
                    </body></html>
                    """,
                    {},
                ),
                "/otp": (
                    200,
                    """
                    <html><head><title>OTP Verification</title></head><body>
                    <h1>Enter verification code</h1>
                    <input id="otp" type="text" autocomplete="one-time-code" name="otp" />
                    <button id="vbtn" type="button" onclick="if(document.getElementById('otp').value==='492817'){window.location='/dashboard';}">Verify</button>
                    </body></html>
                    """,
                    {},
                ),
                "/passkey": (
                    200,
                    """
                    <html><head><title>Sign In</title></head><body>
                    <h1>Sign in with a passkey</h1>
                    <button id="pk" type="button">Use your passkey</button>
                    </body></html>
                    """,
                    {},
                ),
                "/captcha": (
                    200,
                    """
                    <html><head><title>Register</title></head><body>
                    <form><div class="cf-turnstile" style="width:300px;height:65px;">Turnstile</div><button type="submit">Submit</button></form>
                    </body></html>
                    """,
                    {},
                ),
                "/signup-step1": (
                    200,
                    """
                    <html><head><title>Create Account</title></head><body>
                    <h1>Step 1</h1>
                    <form action="/signup-step2" method="get">
                      <input id="em" type="email" name="email" autocomplete="email" required />
                      <button id="next" type="submit">Continue</button>
                    </form>
                    </body></html>
                    """,
                    {},
                ),
                "/signup-step2": (
                    200,
                    """
                    <html><head><title>Create Account - Step 2</title></head><body>
                    <h1>Step 2</h1>
                    <form action="/dashboard" method="get">
                      <input id="pw1" type="password" autocomplete="new-password" required />
                      <input id="pw2" type="password" name="confirm_password" required />
                      <button id="su" type="submit">Create Account</button>
                    </form>
                    </body></html>
                    """,
                    {},
                ),
                "/signup-radio-combo": (
                    200,
                    """
                    <html><head><title>Register</title></head><body>
                    <form>
                      <input id="em" type="email" required />
                      <input id="pw" type="password" autocomplete="new-password" required />
                      <input id="r_biz" type="radio" name="acct_type" value="business" /><label for="r_biz">Business</label>
                      <input id="r_per" type="radio" name="acct_type" value="personal" /><label for="r_per">Personal</label>
                      <div id="cb_cat" role="combobox" aria-controls="lb_cat" aria-label="Category" tabindex="0">Select Category</div>
                      <div id="lb_cat" role="listbox"><div role="option" data-value="tech">Technology & SaaS</div></div>
                      <button id="su" type="submit">Sign Up</button>
                    </form>
                    </body></html>
                    """,
                    {},
                ),
                "/shadow-login": (
                    200,
                    """
                    <html><head><title>Shadow DOM Login</title></head><body>
                    <div id="host"></div>
                    <script>
                      const s = document.getElementById('host').attachShadow({mode: 'open'});
                      s.innerHTML = '<form><input id="sh_em" type="email" autocomplete="email"><input id="sh_pw" type="password" autocomplete="current-password"><button id="sh_go" type="submit">Log In</button></form>';
                    </script>
                    </body></html>
                    """,
                    {},
                ),
                "/signup-optional": (
                    200,
                    """
                    <html><head><title>Register</title></head><body>
                    <form>
                      <input id="em" type="email" required />
                      <input id="pw" type="password" autocomplete="new-password" required />
                      <input id="dob" type="date" name="birthday" />
                      <input id="ph" type="tel" name="phone" />
                      <input id="addr" type="text" name="street_address" />
                      <input id="age" type="number" name="age" />
                      <button id="su" type="submit">Sign Up</button>
                    </form>
                    </body></html>
                    """,
                    {},
                ),
                "/signup-consent": (
                    200,
                    """
                    <html><head><title>Register</title></head><body>
                    <form>
                      <input id="em" type="email" required />
                      <input id="pw" type="password" autocomplete="new-password" required />
                      <input id="tc" type="checkbox" name="terms" required /><label for="tc">I agree to terms</label>
                      <input id="mkt" type="checkbox" name="marketing" /><label for="mkt">Send marketing emails</label>
                      <button id="su" type="submit">Sign Up</button>
                    </form>
                    </body></html>
                    """,
                    {},
                ),
                "/oauth-login": (
                    200,
                    """
                    <html><head><title>Sign In</title></head><body>
                    <button id="goog" type="button">Continue with Google</button>
                    <button id="em_btn" type="button">Sign in with email</button>
                    </body></html>
                    """,
                    {},
                ),
                "/ajax-login": (
                    200,
                    """
                    <html><head><title>AJAX Login</title></head><body>
                    <div id="app">
                      <div id="msg"></div>
                      <form id="f" onsubmit="event.preventDefault(); const p=document.getElementById('pw').value; if(p==='ValidUserPass!2026'){document.getElementById('app').innerHTML='<nav><button id=lo>Log Out</button><a href=/dashboard>Dashboard</a></nav><h1>Authenticated</h1>';}else{document.getElementById('msg').innerHTML='<div role=alert>Incorrect password</div>';}">
                        <input id="em" type="email" autocomplete="email" />
                        <input id="pw" type="password" autocomplete="current-password" />
                        <button id="go" type="submit">Log In</button>
                      </form>
                    </div>
                    </body></html>
                    """,
                    {},
                ),
                "/ambiguous-login": (
                    200,
                    """
                    <html><head><title>Log In</title></head><body>
                    <form action="/home-ambiguous" method="get">
                      <input id="em" type="email" autocomplete="email" />
                      <input id="pw" type="password" autocomplete="current-password" />
                      <button id="go" type="submit">Log In</button>
                    </form>
                    </body></html>
                    """,
                    {},
                ),
                "/home-ambiguous": (
                    200,
                    """
                    <html><head><title>Home</title></head><body>
                    <h1>Welcome</h1>
                    <a href="/login">Log In</a>
                    </body></html>
                    """,
                    {},
                ),
            }

            def _handle_route(route):
                req_url = route.request.url
                path = "/" + req_url.split("local.test/", 1)[-1].split("?", 1)[0]
                hits[path] = hits.get(path, 0) + 1
                if path == "/login-submit" and route.request.method == "POST":
                    route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body='<script>window.location="/dashboard";</script>',
                    )
                    return
                if path in route_map:
                    st, html, hdrs = route_map[path]
                    route.fulfill(status=st, content_type="text/html; charset=utf-8", headers=hdrs, body=html)
                else:
                    route.fulfill(status=404, content_type="text/html; charset=utf-8", body="Not Found")

            ctx.route("http://local.test/**", _handle_route)
            page = ctx.new_page()
            try:
                # 1 & 2. Login page detection + correct credentials -> authenticated state + playbook saved
                _execute_single_task_playwright(
                    context=ctx,
                    page=page,
                    api=None,
                    campaign_id="e2e",
                    task={"task_id": "t1", "order_index": 1, "target_url": f"{base}/login", "domain_name": "local.test", "submission_type": "Profile Creation"},
                    project_kit=kit,
                    skip_gated=True,
                    playbook_path=pb_file,
                )
                assert "/dashboard" in page.url or "/account/profile" in page.url
                assert get_verified_password("local.test", "owner@examplebrand.com", playbook_path=pb_file) == "ValidUserPass!2026"

                # 3, 4, 5. Incorrect password, invalid email, locked account in real Chromium DOM
                for path, expected_err in (
                    ("/login-wrong-pwd", "WRONG_PASSWORD"),
                    ("/login-bad-email", "INVALID_EMAIL"),
                    ("/login-locked", "ACCOUNT_LOCKED"),
                ):
                    page.goto(f"{base}{path}", wait_until="domcontentloaded")
                    snap = page.evaluate(DOM_EXTRACTION_JS)
                    assert classify_login_error(" ".join(snap["validation_errors"])) == expected_err

                # 6 & 7. HTTP 403 & HTTP 429 retry prevention
                ok403, st403 = _navigate_resilient_with_status(page, f"{base}/forbidden", "")
                assert ok403 and st403 == 403
                assert classify_auth_screen(page.evaluate(DOM_EXTRACTION_JS), page.url, http_status=st403) == "ACCESS_DENIED"

                hits_before = hits.get("/rate-limited", 0)
                _execute_single_task_playwright(
                    context=ctx,
                    page=page,
                    api=None,
                    campaign_id="e2e",
                    task={"task_id": "t429", "order_index": 2, "target_url": f"{base}/rate-limited", "domain_name": "rate.local", "submission_type": "Profile Creation"},
                    project_kit=kit,
                    skip_gated=True,
                    playbook_path=pb_file,
                )
                assert hits.get("/rate-limited", 0) - hits_before == 1  # No retries!

                # 8. Password reset page
                page.goto(f"{base}/forgot-password", wait_until="domcontentloaded")
                assert classify_auth_screen(page.evaluate(DOM_EXTRACTION_JS), page.url) == "PASSWORD_RESET"

                # 9. Email verification page with Resend input
                page.goto(f"{base}/verify-pending", wait_until="domcontentloaded")
                assert classify_auth_screen(page.evaluate(DOM_EXTRACTION_JS), page.url) == "EMAIL_VERIFICATION"

                # 10. OTP submission & post-submission confirmation
                page.goto(f"{base}/otp", wait_until="domcontentloaded")
                snap_otp = page.evaluate(DOM_EXTRACTION_JS)
                assert classify_auth_screen(snap_otp, page.url) == "MFA_OTP"
                page.locator("#otp").fill("492817")
                page.locator("#vbtn").click()
                page.wait_for_url("**/dashboard", timeout=4000)
                assert verify_login_outcome(f"{base}/otp", page.url, snap_otp, page.evaluate(DOM_EXTRACTION_JS))["outcome"] == "AUTHENTICATED"

                # 11. Passkey/WebAuthn pause
                page.goto(f"{base}/passkey", wait_until="domcontentloaded")
                snap_pk = page.evaluate(DOM_EXTRACTION_JS)
                assert classify_auth_screen(snap_pk, page.url) == "UNSUPPORTED_AUTH"
                assert detect_human_verification_gate("", page.url, page.title(), dom_snapshot=snap_pk)["gate_type"] == "MFA_OR_PASSKEY"

                # 12. CAPTCHA pause
                page.goto(f"{base}/captcha", wait_until="domcontentloaded")
                snap_cap = page.evaluate(DOM_EXTRACTION_JS)
                assert detect_human_verification_gate("", page.url, page.title(), dom_snapshot=snap_cap)["gate_type"] == "CAPTCHA"

                # 13. Multi-step signup
                page.goto(f"{base}/signup-step1", wait_until="domcontentloaded")
                assert classify_auth_screen(page.evaluate(DOM_EXTRACTION_JS), page.url) == "AUTH_EMAIL_STEP"
                page.locator("#em").fill("owner@examplebrand.com")
                page.locator("#next").click()
                page.wait_for_url("**/signup-step2*", timeout=4000)
                assert classify_auth_screen(page.evaluate(DOM_EXTRACTION_JS), page.url) == "SIGNUP"

                # 14. Radio buttons & custom comboboxes
                page.goto(f"{base}/signup-radio-combo", wait_until="domcontentloaded")
                p14 = plan_form_actions(page.evaluate(DOM_EXTRACTION_JS), kit, "Profile Creation", page_url=page.url)
                p14_map = {x["selector"]: x["action"] for x in p14["fills"]}
                assert p14_map["#r_biz"] == "check" and p14_map["#cb_cat"] == "select_combobox"

                # 15. Open Shadow DOM extraction
                page.goto(f"{base}/shadow-login", wait_until="domcontentloaded")
                snap_sh = page.evaluate(DOM_EXTRACTION_JS)
                assert len(snap_sh["fields"]) >= 2

                # 16. Required vs optional fields (no synthetic defaults)
                page.goto(f"{base}/signup-optional", wait_until="domcontentloaded")
                p16 = plan_form_actions(page.evaluate(DOM_EXTRACTION_JS), kit, "Profile Creation", page_url=page.url)
                assert {x["selector"] for x in p16["fills"]} == {"#em", "#pw"}

                # 17. Terms & marketing consent authorization
                page.goto(f"{base}/signup-consent", wait_until="domcontentloaded")
                snap_c = page.evaluate(DOM_EXTRACTION_JS)
                assert plan_form_actions(snap_c, {**kit, "authorize_terms_consent": False}, "Profile Creation", page_url=page.url)["mode"] == "NEEDS_USER_CONSENT"
                p17_ok = plan_form_actions(snap_c, {**kit, "authorize_terms_consent": True}, "Profile Creation", page_url=page.url)
                filled_c = {x["selector"] for x in p17_ok["fills"]}
                assert "#tc" in filled_c and "#mkt" not in filled_c

                # 18. Google OAuth opt-in & permission enforcement
                page.goto(f"{base}/oauth-login", wait_until="domcontentloaded")
                snap_oa = page.evaluate(DOM_EXTRACTION_JS)
                assert plan_form_actions(snap_oa, kit, "Profile Creation", page_url=page.url, prefer_google_oauth=False)["auth_screen"] != "GOOGLE_OAUTH"
                assert plan_form_actions(snap_oa, {**kit, "permit_google_oauth": False}, "Profile Creation", page_url=page.url, prefer_google_oauth=True)["auth_screen"] != "GOOGLE_OAUTH"
                assert plan_form_actions(snap_oa, {**kit, "permit_google_oauth": True}, "Profile Creation", page_url=page.url, prefer_google_oauth=True)["auth_screen"] == "GOOGLE_OAUTH"

                # 19. AJAX login failure & success
                page.goto(f"{base}/ajax-login", wait_until="domcontentloaded")
                snap_ax0 = page.evaluate(DOM_EXTRACTION_JS)
                page.locator("#em").fill("owner@examplebrand.com")
                page.locator("#pw").fill("WrongPwd")
                page.locator("#go").click()
                page.wait_for_timeout(300)
                snap_ax_fail = page.evaluate(DOM_EXTRACTION_JS)
                assert verify_login_outcome(f"{base}/ajax-login", page.url, snap_ax0, snap_ax_fail)["outcome"] == "FAILED"

                page.locator("#pw").fill("ValidUserPass!2026")
                page.locator("#go").click()
                page.wait_for_timeout(300)
                snap_ax_ok = page.evaluate(DOM_EXTRACTION_JS)
                assert verify_login_outcome(f"{base}/ajax-login", page.url, snap_ax0, snap_ax_ok)["outcome"] == "AUTHENTICATED"

                # 20. Ambiguous outcome -> UNCERTAIN, never saves credentials to playbook
                _execute_single_task_playwright(
                    context=ctx,
                    page=page,
                    api=None,
                    campaign_id="e2e",
                    task={"task_id": "t_amb", "order_index": 3, "target_url": f"{base}/ambiguous-login", "domain_name": "ambiguous.local", "submission_type": "Profile Creation"},
                    project_kit=kit,
                    skip_gated=True,
                    playbook_path=pb_file,
                )
                assert get_verified_password("ambiguous.local", "owner@examplebrand.com", playbook_path=pb_file) is None
                assert get_site_playbook("ambiguous.local", playbook_path=pb_file) == {}
            finally:
                ctx.close()
                browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
