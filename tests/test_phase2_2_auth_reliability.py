"""
Phase 2.2 Automated QA & Local Fixture Test Suite.
Covers all 20 required authentication/signup/error/gate HTML fixtures,
email verification freshness/confidence, Google OAuth consent safety,
playbook safety, and local Playwright DOM integration (zero external sites).
"""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

import pytest
from bs4 import BeautifulSoup

from app.agent.dom_planner import (
    classify_auth_screen,
    classify_login_error,
    detect_human_verification_gate,
    is_logged_in_screen,
    plan_form_actions,
    verify_login_outcome,
)
from app.agent.email_verifier import extract_otp_and_verify_link_from_text
from app.agent.site_playbooks import get_site_playbook, record_site_playbook


def _snap_from_html(html: str, url: str = "https://local.test/") -> Dict[str, Any]:
    """Deterministic HTML-to-DOM-snapshot helper mirroring DOM_EXTRACTION_JS for offline fixture tests."""
    soup = BeautifulSoup(html, "lxml")
    forms = soup.find_all("form")

    def form_idx_of(el) -> Any:
        parent_form = el.find_parent("form")
        return forms.index(parent_form) if parent_form in forms else None

    fields = []
    for idx, el in enumerate(soup.select("input, textarea, select, [role='checkbox'], [role='radio'], [role='combobox']")):
        tag = el.name.lower()
        role = (el.get("role") or "").lower()
        ftype = (el.get("type") or ("checkbox" if role == "checkbox" else ("radio" if role == "radio" else ("textarea" if tag == "textarea" else "text")))).lower()
        sel = f"#{el['id']}" if el.get("id") else f"[data-fix='{idx}']"
        lbl_txt = ""
        if el.get("id"):
            lbl = soup.find("label", attrs={"for": el["id"]})
            if lbl:
                lbl_txt = lbl.get_text(" ", strip=True)
        if not lbl_txt:
            pl = el.find_parent("label")
            if pl:
                lbl_txt = pl.get_text(" ", strip=True)
        opts = []
        if tag == "select":
            opts = [{"value": o.get("value", o.get_text(strip=True)), "text": o.get_text(strip=True)} for o in el.find_all("option")]
        elif role == "combobox":
            lb_id = el.get("aria-controls") or el.get("aria-owns")
            if lb_id:
                lb = soup.find(id=lb_id)
                if lb:
                    opts = [{"value": o.get("data-value", o.get_text(strip=True)), "text": o.get_text(strip=True)} for o in lb.select("[role='option']")]
        fields.append({
            "selector": sel,
            "form_idx": form_idx_of(el),
            "tag": tag,
            "role": role,
            "type": ftype,
            "name": el.get("name") or "",
            "id": el.get("id") or "",
            "placeholder": el.get("placeholder") or "",
            "aria_label": el.get("aria-label") or "",
            "autocomplete": el.get("autocomplete") or "",
            "required": el.has_attr("required") or el.get("aria-required") == "true",
            "label": lbl_txt,
            "current_value": el.get("value") or "",
            "maxlength": int(el.get("maxlength") or 0) if str(el.get("maxlength") or "").isdigit() else 0,
            "options": opts,
        })

    buttons = []
    for idx, b in enumerate(soup.select("button, input[type='submit'], [role='button']")):
        txt = (b.get_text(" ", strip=True) or b.get("value") or "").strip()
        if txt:
            buttons.append({
                "selector": f"#{b['id']}" if b.get("id") else f"[data-btn='{idx}']",
                "form_idx": form_idx_of(b),
                "type": (b.get("type") or "button").lower(),
                "text": txt,
            })

    links = []
    for idx, a in enumerate(soup.select("a[href]")):
        links.append({
            "selector": f"#{a['id']}" if a.get("id") else f"[data-lnk='{idx}']",
            "href": a.get("href") or "",
            "text": a.get_text(" ", strip=True),
        })

    val_errs = [
        e.get_text(" ", strip=True)
        for e in soup.select("[role='alert'], [aria-live], .error, .error-message, .alert-danger, .toast")
        if e.get_text(" ", strip=True)
    ]

    h1 = soup.find("h1")
    title = soup.title.get_text(strip=True) if soup.title else ""
    body_txt = soup.body.get_text(" ", strip=True) if soup.body else soup.get_text(" ", strip=True)
    has_otp = any(
        "one-time-code" in (f.get("autocomplete") or "") or "otp" in (f.get("name") or "").lower()
        for f in fields
    )
    return {
        "page_title": title,
        "h1": h1.get_text(" ", strip=True) if h1 else "",
        "visible_captcha_reason": "Google reCAPTCHA checkbox visible" if soup.select(".g-recaptcha") else "",
        "captcha_solved": False,
        "has_otp_inputs": has_otp,
        "otp_filled_len": 0,
        "visible_text_sample": body_txt,
        "validation_errors": val_errs,
        "fields": fields,
        "buttons": buttons,
        "links": links,
    }


BASE_KIT: Dict[str, Any] = {
    "project_url": "https://examplebrand.com/",
    "domain_name": "examplebrand.com",
    "brand_name": "ExampleBrand",
    "username": "examplebrand",
    "contact_email": "owner@examplebrand.com",
    "signup_password": "ValidUserPass!2026",
    "category": "Technology & SaaS",
    "anchor_keywords": ["SaaS", "Automation"],
    "authorize_terms_consent": True,
}


def test_20_local_html_fixtures_classification_and_planning():
    # 1. Normal login page
    f1 = _snap_from_html("""
    <html><head><title>Log In</title></head><body><h1>Sign In</h1>
    <form><input id="em" type="email" autocomplete="email"><input id="pw" type="password" autocomplete="current-password">
    <button id="go" type="submit">Log In</button></form></body></html>""", "https://site.test/login")
    assert classify_auth_screen(f1, "https://site.test/login") == "LOGIN"
    p1 = plan_form_actions(f1, BASE_KIT, "Profile Creation", page_url="https://site.test/login")
    assert p1["mode"] == "FILL_AND_SUBMIT" and p1["submit_selector"] == "#go"

    # 2. Wrong password (must NEVER trigger signup)
    f2 = _snap_from_html("""
    <html><head><title>Log In</title></head><body><h1>Log In</h1>
    <div role="alert">Invalid email or password. Please try again.</div>
    <form><input id="em" type="email"><input id="pw" type="password"><button id="go" type="submit">Log In</button></form>
    </body></html>""", "https://site.test/login")
    assert classify_login_error(" ".join(f2["validation_errors"])) == "WRONG_PASSWORD"

    # 3. Invalid email (must NEVER trigger signup)
    assert classify_login_error("Please enter a valid email address.") == "INVALID_EMAIL"

    # 4. Locked account
    assert classify_login_error("Your account is locked due to too many failed login attempts.") == "ACCOUNT_LOCKED"

    # 5. Login page with "My Account" / "Settings" navigation text (must NOT be LOGGED_IN)
    f5 = _snap_from_html("""
    <html><head><title>Welcome</title></head><body>
    <nav><a href="/account">My Account</a><a href="/settings">Settings</a><a href="/login">Log In</a></nav>
    <h1>Portal</h1></body></html>""", "https://site.test/")
    assert classify_auth_screen(f5, "https://site.test/") != "LOGGED_IN"
    assert is_logged_in_screen(f5, "https://site.test/") is False

    # 6. Genuine logged-in account page (multi-signal)
    f6 = _snap_from_html("""
    <html><head><title>Dashboard</title></head><body>
    <nav><a id="ed" href="/account/profile">Edit Profile</a><button id="lo">Log Out</button></nav>
    <h1>Welcome back</h1></body></html>""", "https://site.test/dashboard")
    assert classify_auth_screen(f6, "https://site.test/dashboard") == "LOGGED_IN"
    assert verify_login_outcome("https://site.test/login", "https://site.test/dashboard", f1, f6)["outcome"] == "AUTHENTICATED"

    # 7. Standard signup page
    f7 = _snap_from_html("""
    <html><head><title>Create Account</title></head><body><h1>Sign Up</h1>
    <form><input id="em" type="email" autocomplete="email"><input id="pw1" type="password" autocomplete="new-password">
    <input id="pw2" type="password" name="confirm_password">
    <input id="tc" type="checkbox" name="terms" required><label for="tc">I agree to terms</label>
    <button id="su" type="submit">Create Account</button></form></body></html>""", "https://site.test/register")
    assert classify_auth_screen(f7, "https://site.test/register") == "SIGNUP"
    assert plan_form_actions(f7, BASE_KIT, "Profile Creation", page_url="https://site.test/register")["mode"] == "FILL_AND_SUBMIT"

    # 8. Signup without <form> wrapper
    f8 = _snap_from_html("""
    <html><head><title>Register</title></head><body><h1>Register</h1>
    <input id="search" type="search" name="q" placeholder="Search">
    <input id="em" type="email" autocomplete="email">
    <input id="pw" type="password" autocomplete="new-password">
    <button id="su" type="button">Create Account</button></body></html>""", "https://site.test/signup")
    p8 = plan_form_actions(f8, BASE_KIT, "Profile Creation", page_url="https://site.test/signup")
    assert p8["mode"] == "FILL_AND_SUBMIT"
    assert {x["selector"] for x in p8["fills"]} == {"#em", "#pw"}

    # 9. Dynamic multi-step signup (step 1 email -> step 2 password)
    f9_step1 = _snap_from_html("""
    <html><head><title>Sign Up</title></head><body><h1>Step 1</h1>
    <form><input id="em" type="email"><button id="next" type="submit">Continue</button></form></body></html>""", "https://site.test/signup")
    assert classify_auth_screen(f9_step1, "https://site.test/signup") == "AUTH_EMAIL_STEP"

    # 10. Optional fields must NEVER be filled with synthetic defaults
    f10 = _snap_from_html("""
    <html><head><title>Sign Up</title></head><body><h1>Register</h1>
    <form><input id="em" type="email" required><input id="pw" type="password" autocomplete="new-password" required>
    <input id="dob" type="date" name="birthday"><input id="ph" type="tel" name="phone">
    <input id="addr" type="text" name="street_address"><input id="age" type="number" name="age">
    <button id="su" type="submit">Sign Up</button></form></body></html>""", "https://site.test/register")
    p10 = plan_form_actions(f10, BASE_KIT, "Profile Creation", page_url="https://site.test/register")
    filled_ids = {x["selector"] for x in p10["fills"]}
    assert filled_ids == {"#em", "#pw"}

    # 11. Radio and dropdown/combobox forms
    f11 = _snap_from_html("""
    <html><head><title>Sign Up</title></head><body><h1>Register</h1>
    <form><input id="em" type="email" required><input id="pw" type="password" autocomplete="new-password" required>
    <input id="r_biz" type="radio" name="acct_type" value="business"><label for="r_biz">Business</label>
    <input id="r_per" type="radio" name="acct_type" value="personal"><label for="r_per">Personal</label>
    <div id="cb_cat" role="combobox" aria-controls="lb_cat" aria-label="Category"></div>
    <div id="lb_cat" role="listbox"><div role="option" data-value="tech">Technology & SaaS</div></div>
    <button id="su" type="submit">Sign Up</button></form></body></html>""", "https://site.test/register")
    p11 = plan_form_actions(f11, BASE_KIT, "Profile Creation", page_url="https://site.test/register")
    p11_map = {x["selector"]: x["action"] for x in p11["fills"]}
    assert p11_map["#r_biz"] == "check"
    assert p11_map["#cb_cat"] == "select_combobox"

    # 12. Email verification page (even with Resend email input)
    f12 = _snap_from_html("""
    <html><head><title>Verify Your Email</title></head><body>
    <h1>Check your inbox</h1><p>We sent a verification link to your email.</p>
    <form><input id="resend_em" type="email"><button type="submit">Resend</button></form></body></html>""", "https://site.test/verify-pending")
    assert classify_auth_screen(f12, "https://site.test/verify-pending") == "EMAIL_VERIFICATION"

    # 13. OTP page
    f13 = _snap_from_html("""
    <html><head><title>Two-Factor Authentication</title></head><body>
    <h1>Enter verification code</h1>
    <form><input id="otp" type="text" autocomplete="one-time-code" name="otp"><button type="submit">Verify</button></form>
    </body></html>""", "https://site.test/otp")
    assert classify_auth_screen(f13, "https://site.test/otp") == "MFA_OTP"

    # 14. Password reset page (must NOT be mistaken for LOGIN)
    f14 = _snap_from_html("""
    <html><head><title>Forgot Password</title></head><body><h1>Reset your password</h1>
    <form><input id="em" type="email"><button type="submit">Send Reset Link</button></form></body></html>""", "https://site.test/forgot-password")
    assert classify_auth_screen(f14, "https://site.test/forgot-password") == "PASSWORD_RESET"
    assert plan_form_actions(f14, BASE_KIT, "Profile Creation", page_url="https://site.test/forgot-password")["mode"] == "STOP_AUTH_STATE"

    # 15. HTTP 403 response
    f15 = _snap_from_html("<html><head><title>403 Forbidden</title></head><body><h1>Access Denied</h1></body></html>", "https://site.test/login")
    assert classify_auth_screen(f15, "https://site.test/login", http_status=403) == "ACCESS_DENIED"
    assert classify_login_error("", http_status=403) == "ACCESS_DENIED"

    # 16. HTTP 429 response
    f16 = _snap_from_html("<html><head><title>429 Too Many Requests</title></head><body><p>Rate limit exceeded. Try again later.</p></body></html>", "https://site.test/login")
    assert classify_auth_screen(f16, "https://site.test/login", http_status=429) == "RATE_LIMITED"
    assert classify_login_error("", http_status=429) == "RATE_LIMITED"

    # 17. CAPTCHA page
    f17 = _snap_from_html("""
    <html><head><title>Register</title></head><body>
    <form><div class="g-recaptcha"></div><button type="submit">Submit</button></form></body></html>""", "https://site.test/register")
    g17 = detect_human_verification_gate("", "https://site.test/register", "Register", dom_snapshot=f17)
    assert g17["gated"] is True and g17["gate_type"] == "CAPTCHA"

    # 18. Passkey/MFA page
    f18 = _snap_from_html("""
    <html><head><title>Sign In</title></head><body><h1>Sign in with a passkey</h1>
    <button id="pk">Use your passkey</button></body></html>""", "https://site.test/login")
    assert classify_auth_screen(f18, "https://site.test/login") == "UNSUPPORTED_AUTH"
    g18 = detect_human_verification_gate("", "https://site.test/login", "Sign In", dom_snapshot=f18)
    assert g18["gated"] is True and g18["gate_type"] == "MFA_OR_PASSKEY"

    # 19. AJAX signup success (no URL change, visible success banner + logged-in nav)
    f19 = _snap_from_html("""
    <html><head><title>Welcome</title></head><body>
    <div role="alert">Account created successfully!</div>
    <nav><a href="/dashboard">Dashboard</a><button id="lo">Log Out</button></nav></body></html>""", "https://site.test/register")
    assert verify_login_outcome("https://site.test/register", "https://site.test/register", f7, f19)["outcome"] == "AUTHENTICATED"

    # 20. False success page (password field disappears, but NO logout/authenticated signals)
    f20 = _snap_from_html("""
    <html><head><title>Home</title></head><body><p>Welcome to our site</p>
    <a href="/login">Log In</a></body></html>""", "https://site.test/")
    assert verify_login_outcome("https://site.test/login", "https://site.test/", f1, f20)["outcome"] == "UNCERTAIN"


def test_consent_oauth_and_email_verification_safety(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "phase22-safety-key-32-bytes-ok!")

    # 1. Terms checkbox must NOT be auto-checked without explicit authorize_terms_consent
    signup_dom = _snap_from_html("""
    <html><head><title>Register</title></head><body>
    <form><input id="em" type="email"><input id="pw" type="password" autocomplete="new-password">
    <input id="tc" type="checkbox" name="terms" required><label for="tc">Agree to Terms</label>
    <button id="su" type="submit">Create Account</button></form></body></html>""", "https://site.test/register")
    no_consent_kit = {**BASE_KIT, "authorize_terms_consent": False}
    plan = plan_form_actions(signup_dom, no_consent_kit, "Profile Creation", page_url="https://site.test/register")
    assert plan["mode"] == "NEEDS_USER_CONSENT"

    # 2. Google OAuth must NOT auto-click when permit_google_oauth is False or prefer_google_oauth is False
    oauth_dom = _snap_from_html("""
    <html><head><title>Sign In</title></head><body>
    <button id="goog" type="button">Continue with Google</button></body></html>""", "https://site.test/login")
    p_no_oauth = plan_form_actions(oauth_dom, BASE_KIT, "Profile Creation", page_url="https://site.test/login", prefer_google_oauth=False)
    assert p_no_oauth["auth_screen"] != "GOOGLE_OAUTH"

    gate_no_consent = detect_human_verification_gate(
        "", "https://accounts.google.com/o/oauth2/v2/auth", "Google",
        dom_snapshot={"fields": [], "buttons": [{"text": "user@gmail.com"}], "links": []},
        allow_oauth_consent=False,
    )
    assert gate_no_consent["gated"] is True and gate_no_consent["gate_type"] == "SSO_LOGIN_WALL"

    # 3. Email verification confidence: unrelated domain email must be low confidence
    unmatched = extract_otp_and_verify_link_from_text(
        subject="Your newsletter code",
        body_text="Your verification code is 593021.",
        target_domain="targetplatform.com",
        sender="news@unrelatedpromo.com",
    )
    assert unmatched["confidence"] == "low"

    matched = extract_otp_and_verify_link_from_text(
        subject="Verify your TargetPlatform account",
        body_text="Your verification code is 593021.",
        target_domain="targetplatform.com",
        sender="noreply@targetplatform.com",
    )
    assert matched["confidence"] == "high" and matched["otp_code"] == "593021"

    # 4. Playbook safety: no plaintext password stored
    pb_file = str(tmp_path / "playbooks.json")
    record_site_playbook("site.test", verified_email="u@site.test", verified_password="RealUserPwd!1", playbook_path=pb_file)
    assert "RealUserPwd!1" not in (tmp_path / "playbooks.json").read_text(encoding="utf-8")
    assert get_site_playbook("site.test", playbook_path=pb_file)["vault_secret_ref"].startswith("vault:pb:site.test:")


def test_local_playwright_dom_extraction_integration():
    """Verify DOM_EXTRACTION_JS + classify_auth_screen against a real local HTTP server in Chromium."""
    pw_mod = pytest.importorskip("playwright.sync_api")
    from app.agent.runner import DOM_EXTRACTION_JS

    html_page = """
    <html><head><title>Local Auth Test</title></head><body>
    <h1>Sign In</h1>
    <div role="alert">Invalid email or password</div>
    <form>
      <input id="em" type="email" autocomplete="email">
      <input id="pw" type="password" autocomplete="current-password">
      <button id="go" type="submit">Log In</button>
    </form>
    </body></html>
    """

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = html_page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with pw_mod.sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True)
            except Exception as exc:
                pytest.skip(f"Chromium binary unavailable in sandbox: {exc}")
            try:
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{port}/login", wait_until="domcontentloaded")
                snap = page.evaluate(DOM_EXTRACTION_JS)
                assert classify_auth_screen(snap, page.url) == "LOGIN"
                assert "Invalid email or password" in snap["validation_errors"]
                assert classify_login_error(" ".join(snap["validation_errors"])) == "WRONG_PASSWORD"
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_error_action_analyzer_live_link_precision_and_google_fallback():
    from app.agent.dom_planner import analyze_page_error_and_action
    from app.agent.runner import _verify_live_backlink_in_html

    assert analyze_page_error_and_action("Username is taken, please choose another", "SIGNUP")["action"] == "RETRY_NEW_USERNAME"
    assert analyze_page_error_and_action("This username has already been taken.", "SIGNUP")["action"] == "RETRY_NEW_USERNAME"
    assert analyze_page_error_and_action("Invalid email/username or password.", "LOGIN")["action"] == "PAUSE_WRONG_PASSWORD"
    assert analyze_page_error_and_action("Please enter a valid URL starting with https://", "SUBMISSION_FORM")["action"] == "RETRY_URL_FORMAT"
    assert analyze_page_error_and_action("Password must contain at least 8 characters and 1 uppercase letter", "SIGNUP")["action"] == "PAUSE_PASSWORD_POLICY"
    assert analyze_page_error_and_action("Website field is required", "SUBMISSION_FORM")["action"] == "PAUSE_REQUIRED_FIELD"
    assert analyze_page_error_and_action("Email already exists", "SIGNUP")["action"] == "SWITCH_TO_LOGIN"
    assert analyze_page_error_and_action("Invalid email or password", "LOGIN")["action"] == "PAUSE_WRONG_PASSWORD"

    # _verify_live_backlink_in_html must NEVER trigger on <input>, [contenteditable], <script>, or /new-story editor URLs
    input_only_html = '<html><body><form><input type="url" value="https://examplebrand.com/"></form><div contenteditable="true">https://examplebrand.com/</div><script>var u="https://examplebrand.com/";</script></body></html>'
    assert _verify_live_backlink_in_html(input_only_html, {"domain_name": "examplebrand.com"}) is False
    real_link_html = '<html><body><p>Profile: <a href="https://examplebrand.com/">ExampleBrand</a></p></body></html>'
    assert _verify_live_backlink_in_html(real_link_html, {"domain_name": "examplebrand.com"}, page_url="https://medium.com/new-story") is False
    assert _verify_live_backlink_in_html(real_link_html, {"domain_name": "examplebrand.com"}, page_url="https://medium.com/@user/my-post") is True

    # Google-only auth page surfaces Google OAuth when explicitly opted in (prefer_google_oauth=True)
    google_only_dom = {
        "page_title": "Sign In",
        "h1": "Sign In",
        "fields": [],
        "buttons": [{"selector": "#g_btn", "type": "button", "text": "Continue with Google"}],
        "links": [],
    }
    p_g = plan_form_actions(google_only_dom, {**BASE_KIT, "permit_google_oauth": True}, "Profile Creation", page_url="https://site.test/login", prefer_google_oauth=True)
    assert p_g["mode"] == "CLICK_ELEMENT" and p_g["auth_screen"] == "GOOGLE_OAUTH"


def test_google_oauth_project_email_isolation_and_chooser_guard(monkeypatch):
    import os
    from app.agent import runner

    base_dir = "/tmp/lp_test_profiles/agent_browser_profile"
    p_a = runner._profile_dir_for_email(base_dir, "ProjectA@gmail.com")
    p_b = runner._profile_dir_for_email(base_dir, "projectb@gmail.com")
    p_a_same = runner._profile_dir_for_email(base_dir, "  projecta@gmail.com ")
    assert p_a != p_b
    assert p_a == p_a_same
    assert os.path.basename(p_a).startswith("acct_")
    assert "agent_browser_profiles" in p_a
    assert runner._profile_dir_for_email(base_dir, "") == base_dir

    # Chooser guard: must pause (SSO_LOGIN_WALL) if only an unrelated Google account is shown
    chooser_dom_wrong = {
        "fields": [],
        "buttons": [{"selector": "#acct1", "type": "button", "text": "other.user@gmail.com"}],
        "links": [],
    }
    g_wrong = detect_human_verification_gate(
        "",
        "https://accounts.google.com/o/oauth2/v2/auth",
        "Sign in - Google Accounts",
        dom_snapshot=chooser_dom_wrong,
        allow_oauth_consent=True,
        expected_email="rwonlineclasses@gmail.com",
    )
    assert g_wrong["gated"] is True and g_wrong["gate_type"] == "SSO_LOGIN_WALL"

    # Chooser guard: allows proceeding when expected project email is present
    chooser_dom_match = {
        "fields": [],
        "buttons": [
            {"selector": "#acct1", "type": "button", "text": "other.user@gmail.com"},
            {"selector": "#acct2", "type": "button", "text": "rwonlineclasses@gmail.com"},
        ],
        "links": [],
    }
    g_match = detect_human_verification_gate(
        "",
        "https://accounts.google.com/o/oauth2/v2/auth",
        "Sign in - Google Accounts",
        dom_snapshot=chooser_dom_match,
        allow_oauth_consent=True,
        expected_email="rwonlineclasses@gmail.com",
    )
    assert g_match["gated"] is False

    # _ensure_google_signin_if_requested targets AccountChooser?Email=<expected_email> and fills only email input
    nav_urls = []
    filled_values = []

    class FakeLocator:
        def __init__(self):
            self.first = self

        def count(self):
            return 1

        def input_value(self):
            return ""

        def fill(self, val):
            filled_values.append(val)

    class FakePage:
        def locator(self, selector):
            assert 'input[type="email"]' in selector
            return FakeLocator()

        def wait_for_timeout(self, _ms):
            return None

        def evaluate(self, _js):
            return False

    cookie_calls = {"n": 0}

    def fake_has_cookies(_ctx):
        cookie_calls["n"] += 1
        return cookie_calls["n"] >= 2

    monkeypatch.setattr(runner, "_has_google_session_cookies", fake_has_cookies)
    monkeypatch.setattr(runner, "_navigate_resilient", lambda _p, url, _ref: nav_urls.append(url))
    monkeypatch.setattr(runner, "_update_browser_hud", lambda *_a, **_kw: None)

    ok = runner._ensure_google_signin_if_requested(object(), FakePage(), expected_email="rwonlineclasses@gmail.com", wait_seconds=5)
    assert ok is True
    assert nav_urls == ["https://accounts.google.com/AccountChooser?Email=rwonlineclasses%40gmail.com"]
    assert filled_values == ["rwonlineclasses@gmail.com"]


def test_post_login_never_clicks_auth_ctas_and_picks_submission_cta():
    logged_in_dom = {
        "page_title": "Welcome",
        "h1": "Home",
        "fields": [],
        "buttons": [
            {"selector": "#btn-signup", "type": "button", "text": "Sign Up"},
            {"selector": "#btn-login", "type": "button", "text": "Log In"},
            {"selector": "#btn-submit", "type": "button", "text": "Submit Post"},
        ],
        "links": [],
    }
    plan = plan_form_actions(
        logged_in_dom,
        BASE_KIT,
        "Editorial / Outreach Only",
        already_registered=True,
        page_url="https://site.test/home",
    )
    assert plan["mode"] == "CLICK_ELEMENT"
    assert plan["target"]["selector"] == "#btn-submit"

    # Even if no submission CTA exists, already_registered=True must not fall back to Sign Up / Log In
    auth_only_header = {
        "page_title": "Home",
        "h1": "Home",
        "fields": [],
        "buttons": [
            {"selector": "#btn-signup", "type": "button", "text": "Sign Up"},
            {"selector": "#btn-login", "type": "button", "text": "Log In"},
        ],
        "links": [],
    }
    plan_none = plan_form_actions(
        auth_only_header,
        BASE_KIT,
        "Editorial / Outreach Only",
        already_registered=True,
        page_url="https://site.test/home",
    )
    assert plan_none["mode"] == "NO_ACTION"


def test_google_oauth_signing_back_in_clicks_continue_before_email_dropdown():
    consent_with_email_pill = {
        "page_title": "Sign in - Google Accounts",
        "h1": "You're signing back in to slideserve.com",
        "visible_text_sample": "You're signing back in to slideserve.com rwonlineclasses@gmail.com Continue Cancel",
        "fields": [],
        "buttons": [
            {"selector": "#acct-pill", "type": "button", "text": "rwonlineclasses@gmail.com"},
            {"selector": "#cancel-btn", "type": "button", "text": "Cancel"},
            {"selector": "#continue-btn", "type": "button", "text": "Continue"},
        ],
        "links": [],
    }
    kit = {**BASE_KIT, "contact_email": "rwonlineclasses@gmail.com", "permit_google_oauth": True}
    plan = plan_form_actions(
        consent_with_email_pill,
        kit,
        "Editorial / Outreach Only",
        page_url="https://accounts.google.com/signin/oauth/id?authuser=0",
        prefer_google_oauth=True,
    )
    assert plan["mode"] == "CLICK_ELEMENT"
    assert plan["auth_screen"] == "GOOGLE_OAUTH_CONSENT"
    assert plan["target"]["selector"] == "#continue-btn"


def test_classifier_confidence_allowlist_identity_and_versioned_playbooks(tmp_path):
    import os
    from app.agent.dom_planner import (
        classify_auth_screen_detailed,
        is_allowed_navigation_url,
        validate_planned_action,
    )
    from app.agent.site_playbooks import (
        cleanup_stale_diagnostic_artifacts,
        compute_auth_metrics,
        is_playbook_stale,
        record_auth_attempt,
        record_playbook_failure,
        record_site_playbook,
        rollback_site_playbook,
    )

    # 1. Confidence-scored classifier
    login_dom = {
        "page_title": "Sign In",
        "h1": "Log In",
        "fields": [
            {"selector": "#em", "type": "email", "name": "email"},
            {"selector": "#pw", "type": "password", "name": "password"},
        ],
        "buttons": [{"selector": "#go", "type": "submit", "text": "Log In"}],
        "links": [],
    }
    cls_hi = classify_auth_screen_detailed(login_dom, page_url="https://site.test/login")
    assert cls_hi["flow"] == "LOGIN"
    assert cls_hi["tier"] == "high"
    assert cls_hi["confidence"] >= 0.80
    assert "visible_password_input" in cls_hi["evidence"]

    empty_dom = {"page_title": "", "h1": "", "fields": [], "buttons": [], "links": []}
    cls_low = classify_auth_screen_detailed(empty_dom, page_url="https://site.test/")
    assert cls_low["tier"] == "low"
    assert "empty_dom_snapshot" in cls_low["unknowns"]

    # 2. Allowlist + domain boundary validation
    assert is_allowed_navigation_url("/profile", "https://site.test/login") is True
    assert is_allowed_navigation_url("https://evil-ad.example/click", "https://site.test/login") is False
    assert is_allowed_navigation_url("javascript:alert(1)", "https://site.test/login") is False
    assert is_allowed_navigation_url("https://accounts.google.com/o/oauth2/v2/auth", "https://site.test/login", allow_oauth=True) is True
    bad_plan = {"mode": "CLICK_LINK", "nav_selector": "#x", "nav_href": "https://evil-ad.example/phish"}
    assert validate_planned_action(bad_plan, "https://site.test/login")["valid"] is False

    # 3. Account identity match vs mismatch in verify_login_outcome
    before_login = {"fields": [{"type": "email"}, {"type": "password"}], "buttons": [], "links": []}
    after_matched = {
        "fields": [],
        "buttons": [{"text": "Log out"}],
        "links": [{"text": "rwonlineclasses@gmail.com"}],
        "visible_text_sample": "Dashboard rwonlineclasses@gmail.com Edit Profile",
    }
    out_ok = verify_login_outcome(
        "https://site.test/login",
        "https://site.test/dashboard",
        before_login,
        after_matched,
        expected_email="rwonlineclasses@gmail.com",
    )
    assert out_ok["outcome"] == "AUTHENTICATED"
    assert "account_identity_matched" in out_ok["signals"]

    after_wrong_acct = {
        "fields": [],
        "buttons": [{"text": "Log out"}],
        "links": [{"text": "other.person@gmail.com"}],
        "visible_text_sample": "Dashboard other.person@gmail.com",
    }
    out_mismatch = verify_login_outcome(
        "https://site.test/login",
        "https://site.test/dashboard",
        before_login,
        after_wrong_acct,
        expected_email="rwonlineclasses@gmail.com",
    )
    assert out_mismatch["outcome"] == "UNCERTAIN"
    assert "account_identity_mismatch" in out_mismatch["signals"]

    # 4. Versioned playbooks, failure decay, rollback, metrics, and artifact cleanup
    pb_file = str(tmp_path / "playbooks.json")
    v1 = record_site_playbook(
        "https://site.test",
        auth_url="https://site.test/login",
        succeeded=True,
        field_hints={"email": ["label:Email"]},
        playbook_path=pb_file,
    )
    assert v1["version"] == 1
    assert v1["field_hints"]["email"] == ["label:Email"]
    v2 = record_site_playbook(
        "https://site.test",
        auth_url="https://site.test/v2/signin",
        succeeded=True,
        playbook_path=pb_file,
    )
    assert v2["version"] == 2
    assert len(v2["history"]) == 1

    rolled = rollback_site_playbook("https://site.test", playbook_path=pb_file)
    assert rolled is not None and rolled["auth_url"] == "https://site.test/login"

    for _ in range(5):
        pb_after_fail = record_playbook_failure("https://site.test", reason="Selector changed", playbook_path=pb_file)
    assert is_playbook_stale(pb_after_fail) is True

    record_auth_attempt("https://site.test", "LOGIN", "AUTHENTICATED", playbook_path=pb_file)
    record_auth_attempt("https://site.test", "CAPTCHA", "CLEARED", human_handoff=True, recovered=True, playbook_path=pb_file)
    metrics = compute_auth_metrics(playbook_path=pb_file)
    assert metrics["verified_login_success_rate"] == 1.0
    assert metrics["human_handoff_rate"] == 0.5
    assert metrics["recovery_rate"] == 1.0

    diag_dir = tmp_path / "diag"
    diag_dir.mkdir()
    old_shot = diag_dir / "old.png"
    old_shot.write_bytes(b"png")
    os.utime(old_shot, (1000, 1000))
    assert cleanup_stale_diagnostic_artifacts(str(diag_dir), max_age_hours=24) == 1
    assert not old_shot.exists()


def test_teach_mode_safe_learning_and_playbook_replay(tmp_path):
    from app.agent.runner import _extract_safe_teach_learning
    from app.agent.site_playbooks import get_site_playbook, record_site_playbook

    raw_events = [
        {"kind": "click", "label": "My Account", "selector": "#acct-menu", "url": "https://site.test/dashboard"},
        {"kind": "click", "label": "Edit Profile", "selector": "#edit-prof", "url": "https://site.test/dashboard"},
        {"kind": "field", "type": "password", "name": "pwd", "label": "Password", "selector": "#pwd", "url": "https://site.test/account"},
        {"kind": "field", "type": "text", "name": "otp_code", "label": "OTP Code", "selector": "#otp", "url": "https://site.test/account"},
        {"kind": "field", "type": "url", "name": "website", "label": "Website URL", "selector": "#website", "url": "https://site.test/account/profile?tab=1"},
        {"kind": "field", "type": "textarea", "name": "bio", "label": "Short Bio", "selector": "#bio", "url": "https://site.test/account/profile?tab=1"},
    ]
    learned = _extract_safe_teach_learning(raw_events)
    assert len(learned["nav_steps"]) == 2
    assert learned["nav_steps"][0]["label"] == "My Account"
    assert "project_url" in learned["field_hints"]
    assert "short_bio" in learned["field_hints"]
    assert "password" not in str(learned["field_hints"]).lower()
    assert "otp" not in str(learned["field_hints"]).lower()
    assert learned["profile_or_submit_url"] == "https://site.test/account/profile"

    pb_file = str(tmp_path / "teach_pb.json")
    record_site_playbook(
        "https://site.test",
        nav_steps=learned["nav_steps"],
        field_hints=learned["field_hints"],
        blocked_selectors=["#wrong-btn"],
        playbook_path=pb_file,
    )
    loaded = get_site_playbook("https://site.test", playbook_path=pb_file)
    assert loaded["blocked_selectors"] == ["#wrong-btn"]
    assert len(loaded["nav_steps"]) == 2

    dom = {
        "page_title": "Dashboard",
        "h1": "Dashboard",
        "fields": [],
        "buttons": [
            {"selector": "#wrong-btn", "type": "button", "text": "Dashboard"},
            {"selector": "#acct-menu", "type": "button", "text": "My Account"},
        ],
        "links": [],
    }
    plan = plan_form_actions(
        dom,
        BASE_KIT,
        "Editorial / Outreach Only",
        already_registered=True,
        page_url="https://site.test/dashboard",
        learned_playbook=loaded,
    )
    assert plan["mode"] == "CLICK_ELEMENT"
    assert plan["target"]["selector"] == "#acct-menu"

    # Also verify learned field_hints map unfamiliar/custom field selectors to project_kit values
    custom_form_dom = {
        "page_title": "Edit Profile",
        "h1": "Profile",
        "fields": [
            {"selector": "#website", "tag": "input", "type": "text", "name": "f_99", "label": "Custom Link"},
        ],
        "buttons": [{"selector": "#save", "type": "submit", "text": "Save"}],
        "links": [],
    }
    form_plan = plan_form_actions(
        custom_form_dom,
        BASE_KIT,
        "Editorial / Outreach Only",
        already_registered=True,
        page_url="https://site.test/account/profile",
        learned_playbook=loaded,
    )
    assert form_plan["mode"] == "FILL_AND_SUBMIT"
    assert form_plan["fills"][0]["purpose"] == "project_url"
    assert form_plan["fills"][0]["value"] == BASE_KIT["project_url"]

    # When user already checked the Terms checkbox in Chrome (checked=True), do NOT re-pause for consent
    checked_terms_dom = {
        "page_title": "Post Ad",
        "h1": "Post Ad",
        "fields": [
            {"selector": "#em", "tag": "input", "type": "email", "name": "email", "label": "Email"},
            {"selector": "#terms", "tag": "input", "type": "checkbox", "name": "terms", "label": "I agree to the terms of use", "checked": True},
        ],
        "buttons": [{"selector": "#post", "type": "submit", "text": "Post Now"}],
        "links": [],
    }
    resumed_plan = plan_form_actions(checked_terms_dom, BASE_KIT, "Editorial / Outreach Only", page_url="https://site.test/post")
    assert resumed_plan["mode"] == "FILL_AND_SUBMIT"
    assert resumed_plan["submit_selector"] == "#post"


def test_pdf_and_ppt_asset_upload_and_smart_selection(tmp_path, monkeypatch):
    import base64
    import json
    from pathlib import Path
    from app.web import server as srv

    pdf_file = tmp_path / "company.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n%test\n")
    ppt_file = tmp_path / "slides.pptx"
    ppt_file.write_bytes(b"PK\x03\x04testpptx")

    kit_assets = {**BASE_KIT, "pdf_file_path": str(pdf_file), "ppt_file_path": str(ppt_file)}

    ppt_dom = {
        "page_title": "Upload Presentation",
        "h1": "Upload PPT",
        "fields": [
            {"selector": "#title", "tag": "input", "type": "text", "name": "title", "label": "Title"},
            {"selector": "#file", "tag": "input", "type": "file", "name": "presentation", "accept": ".ppt,.pptx", "label": "Upload PPT"},
        ],
        "buttons": [{"selector": "#submit", "type": "submit", "text": "Upload"}],
        "links": [],
    }
    p_ppt = plan_form_actions(ppt_dom, kit_assets, "PDF / Doc Submission", page_url="https://slides.test/upload")
    assert p_ppt["mode"] == "FILL_AND_SUBMIT"
    upload_ppt = [f for f in p_ppt["fills"] if f["action"] == "upload"][0]
    assert upload_ppt["value"] == str(ppt_file)

    pdf_dom = {
        "page_title": "Upload PDF",
        "h1": "Upload PDF",
        "fields": [
            {"selector": "#title", "tag": "input", "type": "text", "name": "title", "label": "Title"},
            {"selector": "#file", "tag": "input", "type": "file", "name": "document", "accept": ".pdf", "label": "Select PDF"},
        ],
        "buttons": [{"selector": "#submit", "type": "submit", "text": "Upload"}],
        "links": [],
    }
    p_pdf = plan_form_actions(pdf_dom, kit_assets, "PDF / Doc Submission", page_url="https://pdf.test/upload")
    assert p_pdf["mode"] == "FILL_AND_SUBMIT"
    upload_pdf = [f for f in p_pdf["fills"] if f["action"] == "upload"][0]
    assert upload_pdf["value"] == str(pdf_file)

    # Server upload + download endpoint validation (isolated in tmp_path via monkeypatch cwd)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(srv, "_is_agent_request_authorized", lambda _h: True)
    monkeypatch.setattr(srv, "_is_dashboard_auth_required", lambda: False)

    bad_status, _, _ = srv.handle_web_request(
        method="POST",
        raw_path="/api/agent/upload-asset",
        raw_body=json.dumps({
            "kind": "pdf",
            "filename": "fake.pdf",
            "content_base64": base64.b64encode(b"NOT_A_PDF").decode(),
        }),
        headers={"Authorization": "Bearer test"},
    )
    assert bad_status == 400

    ok_status, _, ok_payload = srv.handle_web_request(
        method="POST",
        raw_path="/api/agent/upload-asset",
        raw_body=json.dumps({
            "kind": "pdf",
            "filename": "brochure.pdf",
            "content_base64": base64.b64encode(b"%PDF-1.4\nhello").decode(),
        }),
        headers={"Authorization": "Bearer test"},
    )
    assert ok_status == 200
    assert ok_payload["asset_id"].startswith("pdf_")
    assert Path("./data/agent_assets", ok_payload["asset_id"]).exists()

    get_status, get_ctype, get_bytes = srv.handle_web_request(
        method="GET",
        raw_path=f"/api/agent/assets/{ok_payload['asset_id']}",
        headers={"Authorization": "Bearer test"},
    )
    assert get_status == 200
    assert get_ctype == "application/pdf"
    assert get_bytes.startswith(b"%PDF-1.4")


def test_20_backlink_type_discovery_requirements_and_strategy_planning(tmp_path):
    from app.agent.backlink_strategy import (
        BACKLINK_TYPE_BLUEPRINTS,
        analyze_backlink_requirements,
        discover_live_backlink_type,
        generate_outreach_summary,
    )

    assert len(BACKLINK_TYPE_BLUEPRINTS) == 20

    # 1. PPT Document Sharing detection + missing ppt_file_path check
    ppt_dom = {
        "page_title": "Share PowerPoint Slides",
        "h1": "Upload Presentation",
        "fields": [{"selector": "#f", "type": "file", "accept": ".ppt,.pptx", "label": "Upload PPTX"}],
        "buttons": [{"selector": "#up", "type": "button", "text": "Upload Presentation"}],
        "links": [],
    }
    d_ppt = discover_live_backlink_type(ppt_dom, page_url="https://slides.example/upload")
    assert d_ppt["backlink_type"] == "Document Sharing"
    req_missing = analyze_backlink_requirements("Document Sharing", BASE_KIT)
    assert req_missing["ready"] is False
    assert "ppt_file_path" in req_missing["missing_requirements"]

    ppt_file = tmp_path / "deck.pptx"
    ppt_file.write_bytes(b"PK\x03\x04deck")
    req_ok = analyze_backlink_requirements("Document Sharing", {**BASE_KIT, "ppt_file_path": str(ppt_file)})
    assert req_ok["ready"] is True

    # 2. Blog Commenting detection
    comment_dom = {
        "page_title": "SEO Tips Blog",
        "h1": "Leave a Reply",
        "fields": [
            {"selector": "#author", "type": "text", "name": "author", "label": "Name"},
            {"selector": "#url", "type": "url", "name": "url", "label": "Website"},
            {"selector": "#comment", "tag": "textarea", "type": "textarea", "name": "comment", "label": "Comment"},
        ],
        "buttons": [{"selector": "#post", "type": "submit", "text": "Post Comment"}],
        "links": [],
    }
    d_cmt = discover_live_backlink_type(comment_dom, page_url="https://blog.example/seo-tips")
    assert d_cmt["backlink_type"] == "Blog Commenting"

    # 3. Directory Submission strategy guides planner CTA
    dir_dom = {
        "page_title": "Free Web Directory",
        "h1": "Web Directory",
        "fields": [],
        "buttons": [],
        "links": [{"selector": "#add-url", "href": "/submit-url", "text": "Submit URL"}],
    }
    d_dir = discover_live_backlink_type(dir_dom, page_url="https://dir.example/")
    assert d_dir["backlink_type"] == "Directory Submission"
    plan_dir = plan_form_actions(dir_dom, BASE_KIT, "Editorial / Outreach Only", page_url="https://dir.example/", backlink_strategy=d_dir)
    assert plan_dir["mode"] == "CLICK_LINK"
    assert plan_dir["target"]["selector"] == "#add-url"

    # 4. Outreach-only Podcast Backlinks summary
    pod_dom = {
        "page_title": "Marketing Podcast",
        "h1": "Be a Guest on Our Podcast",
        "fields": [],
        "buttons": [],
        "links": [{"selector": "#contact", "href": "/contact", "text": "Contact"}],
    }
    d_pod = discover_live_backlink_type(pod_dom, page_url="https://podcast.example/")
    assert d_pod["backlink_type"] == "Podcast Backlinks"
    assert d_pod["mode"] == "outreach"
    pitch = generate_outreach_summary("Podcast Backlinks", "https://podcast.example/", pod_dom, BASE_KIT)
    assert "Podcast Backlinks Outreach Ready" in pitch
    assert BASE_KIT["project_url"] in pitch


def test_2fa_promo_banner_on_dashboard_not_treated_as_otp_gate():
    squarespace_dash = {
        "page_title": "Squarespace — Account Dashboard",
        "h1": "Dashboard",
        "visible_text_sample": (
            "Secure your account with Two-factor Authentication "
            "Keep your Squarespace account secure by adding an additional layer of security, "
            "two-factor authentication (2FA). Dashboard Domains CREATE WEBSITE"
        ),
        "has_otp_inputs": False,
        "fields": [],
        "buttons": [{"selector": "#create-site", "type": "button", "text": "CREATE WEBSITE"}],
        "links": [{"selector": "#dash", "href": "/dashboard", "text": "Dashboard"}],
    }
    gate = detect_human_verification_gate(
        "",
        "https://account.squarespace.com/",
        "Squarespace — Account Dashboard",
        dom_snapshot=squarespace_dash,
    )
    assert gate["gated"] is False

    plan = plan_form_actions(
        squarespace_dash,
        BASE_KIT,
        "Profile Creation",
        already_registered=True,
        page_url="https://account.squarespace.com/",
    )
    assert plan["mode"] == "CLICK_ELEMENT"
    assert plan["target"]["selector"] == "#create-site"






