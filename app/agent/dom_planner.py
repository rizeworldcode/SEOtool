"""
LinkPilot AI — Form-Scoped Autonomous Auth (Login/Signup) & Backlink DOM Planner.
app/agent/dom_planner.py

Specializes in rock-solid Login & Signup execution before backlink placement:
  1. Uses `autocomplete`, `name`, `id`, `placeholder`, `label`, and `form_idx` so it
     never confuses Login vs Signup, never skips Confirm Password fields, never clicks
     buttons outside the active `<form>`, and always prefers the user's exact Email + Password.
  2. Automatic Auth State Classification:
     - `LOGIN`: Single password + login cues -> fills ONLY email/username + password, clicks Login.
     - `SIGNUP`: Create-account / 2-password / signup cues -> fills signup fields + accepts terms, clicks Signup.
     - `AUTH_EMAIL_STEP`: Multi-step wizard (Google, Medium, etc.) -> fills email, clicks Continue/Next.
     - `LOGGED_IN`: Detected authenticated dashboard/profile -> seeks Edit Profile / Add Website / Submit URL.
  3. Built-in Signup <-> Login Fallback Signals:
     - Recognizes "already exists / already registered" -> auto-switches to Login flow.
     - Recognizes "invalid password / account not found" -> auto-switches to Signup flow.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlsplit

import httpx
from loguru import logger

HUMAN_GATE_WIDGET_MARKERS: tuple[tuple[str, str], ...] = (
    ('class="cf-turnstile', "Cloudflare Turnstile human verification widget"),
    ("class='cf-turnstile", "Cloudflare Turnstile human verification widget"),
    ("challenges.cloudflare.com/turnstile", "Cloudflare Turnstile verification frame"),
    ("cf-browser-verification", "Cloudflare browser verification gate"),
    ('class="g-recaptcha', "Google reCAPTCHA checkbox widget"),
    ("class='g-recaptcha", "Google reCAPTCHA checkbox widget"),
    ("recaptcha/api2/bframe", "Google reCAPTCHA active challenge"),
    ('class="h-captcha', "hCaptcha verification widget"),
    ("class='h-captcha", "hCaptcha verification widget"),
    ("altcha-widget", "Altcha verification widget"),
)

HUMAN_GATE_TITLE_MARKERS: tuple[tuple[str, str], ...] = (
    ("just a moment", "Cloudflare anti-bot interstitial active"),
    ("attention required", "Cloudflare security block / verification page"),
    ("verify you are human", "Human verification gate active"),
    ("security check", "Website security check requires manual action"),
    ("access denied", "Access denied / firewall page"),
)

CAPTCHA_TEXT_MARKERS: tuple[str, ...] = (
    "confirm you are not a robot",
    "verify you are not a robot",
    "please verify you are human",
    "complete the captcha",
    "solve the captcha",
    "captcha verification failed",
)

EXTERNAL_SSO_LOGIN_HOSTS: tuple[str, ...] = (
    "accounts.google.com",
    "appleid.apple.com",
    "login.microsoftonline.com",
    "login.live.com",
    "www.facebook.com/login",
    "api.twitter.com/oauth",
)

OTP_TEXT_MARKERS: tuple[str, ...] = (
    "enter verification code",
    "enter the verification code",
    "one-time password",
    "enter the 6-digit code",
    "enter 6-digit code",
    "two-factor authentication",
    "check your email for a code",
    "we sent a verification code",
    "confirm your email address to continue",
)

EMAIL_VERIFICATION_SENT_MARKERS: tuple[str, ...] = (
    "check your email",
    "check your inbox",
    "verify your email",
    "confirmation email sent",
    "we sent a verification link",
    "we sent an email",
    "activate your account",
    "click the link in the email",
)

SIGNUP_TO_LOGIN_ERROR_MARKERS: tuple[str, ...] = (
    "already registered",
    "already exists",
    "already in use",
    "already taken",
    "already have an account",
    "email is taken",
    "account with this email",
    "duplicate email",
)

LOGIN_TO_SIGNUP_ERROR_MARKERS: tuple[str, ...] = (
    "no account found",
    "account not found",
    "user not found",
    "does not exist",
    "doesn't exist",
    "not registered",
    "couldn't find your",
)

WRONG_PASSWORD_MARKERS: tuple[str, ...] = (
    "invalid email or password",
    "invalid email/username or password",
    "invalid username or password",
    "incorrect email or password",
    "incorrect username or password",
    "wrong password",
    "incorrect password",
    "invalid password",
    "invalid credentials",
    "authentication failed",
)

INVALID_EMAIL_MARKERS: tuple[str, ...] = (
    "invalid email",
    "enter a valid email",
    "valid email address",
    "malformed email",
)

ACCOUNT_LOCKED_MARKERS: tuple[str, ...] = (
    "account locked",
    "account is locked",
    "account has been locked",
    "too many failed login",
    "temporarily locked",
    "account suspended",
    "account disabled",
)

RATE_LIMIT_MARKERS: tuple[str, ...] = (
    "too many requests",
    "rate limit",
    "rate-limit",
    "429",
    "try again later",
    "slow down",
)

ACCESS_DENIED_MARKERS: tuple[str, ...] = (
    "403 forbidden",
    "access denied",
    "you do not have permission",
    "not authorized to access",
    "blocked by security",
)

PASSWORD_RESET_MARKERS: tuple[str, ...] = (
    "reset your password",
    "forgot your password",
    "forgot password",
    "send reset link",
    "password recovery",
    "recover your account",
)

PASSKEY_UNSUPPORTED_MARKERS: tuple[str, ...] = (
    "sign in with a passkey",
    "use your passkey",
    "insert your security key",
    "touch your security key",
    "webauthn",
)

OAUTH_SKIP_TOKENS: tuple[str, ...] = (
    "with google",
    "with facebook",
    "with apple",
    "with microsoft",
    "with twitter",
    "with github",
    "with discord",
    "with linkedin",
    "with spotify",
    "single sign-on",
    "continue with sso",
    "log in with",
    "sign in with",
)

FILE_PICKER_TRAP_TOKENS: tuple[str, ...] = (
    "upload from computer",
    "choose file",
    "select file",
    "browse files",
    "from device",
    "from google drive",
    "from dropbox",
    "record screen",
)

GOOGLE_OAUTH_CTAS: tuple[str, ...] = (
    "continue with google",
    "sign in with google",
    "sign up with google",
    "join with google",
    "register with google",
    "log in with google",
    "login with google",
    "use google",
    "google account",
)

EMAIL_EXPAND_CTAS: tuple[str, ...] = (
    "sign up with email",
    "continue with email",
    "register with email",
    "login with email",
    "sign in with email",
    "use email",
    "use your email",
    "with email",
)

SURVEY_SKIP_CTAS: tuple[str, ...] = (
    "skip for now",
    "skip this",
    "maybe later",
    "do this later",
    "not now",
    "skip",
)

PROFILE_BIO_NAV_CTAS: tuple[str, ...] = (
    "account details",
    "personal details",
    "edit profile",
    "edit account",
    "profile settings",
    "account settings",
    "public profile",
    "profile information",
    "customize profile",
    "publish an ad",
    "post free ad",
    "post an ad",
    "post ad",
    "add listing",
    "create listing",
    "submit listing",
    "add business",
    "add website",
    "create website",
    "create a website",
    "submit site",
    "submit url",
    "add link",
    "new link",
    "new story",
    "write a story",
    "new article",
    "write article",
    "submit article",
    "submit post",
    "create post",
    "new post",
    "signature",
    "my profile",
    "view profile",
    "settings",
    "write",
    "dashboard",
)

LOGGED_IN_NAV_MARKERS: tuple[str, ...] = (
    "log out",
    "logout",
    "sign out",
    "signout",
    "edit profile",
    "account details",
    "account settings",
    "profile settings",
    "my dashboard",
    "my account",
    "publish an ad",
    "post free ad",
)

PLATFORM_POST_AUTH_PATHS: Dict[str, tuple[str, ...]] = {
    "xenforo": ("/account/account-details", "/account/signature", "/account/"),
    "phpbb": ("/ucp.php?i=173", "/ucp.php?i=profile"),
    "wordpress": ("/wp-admin/profile.php", "/profile/", "/my-account/"),
    "osclass": ("/item/new", "/post-ad", "/user/profile"),
    "classifieds": ("/post-ad", "/post-free-ad", "/add-listing", "/submit-ad", "/item/new", "/profile"),
    "web2_blog": ("/new-story", "/publish", "/settings/profile", "/edit-profile", "/dashboard"),
    "generic": ("/account/account-details", "/settings/profile", "/profile/edit", "/edit-profile", "/profile", "/add-listing", "/post-ad", "/submit"),
}

SWITCH_TO_LOGIN_CTAS: tuple[str, ...] = (
    "log in",
    "sign in",
    "login",
    "already have an account",
)

SWITCH_TO_SIGNUP_CTAS: tuple[str, ...] = (
    "sign up",
    "create account",
    "create an account",
    "register",
    "join free",
    "get started",
)

NAV_CTA_KEYWORDS_BY_TYPE: Dict[str, tuple[str, ...]] = {
    "Editorial / Outreach Only": ("create account", "sign up", "register", "sign in", "log in", "login", "post free ad", "post ad", "submit site", "write for us"),
    "Guest Posting": ("write for us", "guest post", "contribute", "submit article", "become a contributor", "sign up", "register", "log in"),
    "Article Submission": ("submit article", "publish article", "create account", "sign up", "register", "log in", "sign in"),
    "Directory Submission": ("submit site", "submit url", "add url", "add site", "suggest site", "submit link", "add listing", "register", "sign up"),
    "Business Listing": ("add business", "add listing", "claim listing", "list your business", "free listing", "register", "sign up", "log in"),
    "Classifieds": ("post free ad", "post ad", "place ad", "publish ad", "post classified", "register", "sign up", "log in"),
    "Forum Participation": ("register", "sign up", "create account", "log in", "sign in"),
    "Question Answers (Q&A)": ("sign up", "register", "create account", "log in", "sign in"),
    "Social Bookmarking": ("sign up", "register", "create account", "get started", "submit link", "add bookmark", "log in", "sign in"),
    "Profile Creation": ("sign up", "register", "create account", "claim your link", "create your page", "get started", "log in", "sign in", "join"),
    "Web 2.0 Blogs": ("create account", "sign up", "register", "create your blog", "start a blog", "get started", "log in", "sign in"),
    "Image Submission": ("sign up", "register", "create account", "log in", "sign in"),
    "Infographic Submission": ("submit infographic", "sign up", "register", "create account", "log in"),
    "PDF / Doc Submission": ("sign up", "register", "create account", "log in", "sign in"),
    "Video Submission": ("sign up", "register", "create account", "join", "log in", "sign in"),
    "Digital PR / HARO": ("submit press release", "register", "sign up", "get started", "log in"),
    "Pinterest / Behance": ("sign up", "register", "create account", "log in", "sign in"),
    "Reddit / Scoop.it": ("sign up", "register", "create account", "log in", "sign in"),
    "Blog Commenting": ("leave a comment", "add comment", "write a comment", "post comment", "reply"),
}

FALLBACK_AUTH_CTAS: tuple[str, ...] = (
    "create account",
    "sign up",
    "register",
    "post free ad",
    "post ad",
    "submit site",
    "submit url",
    "add listing",
    "log in",
    "sign in",
    "login",
    "get started",
    "join",
)

CTA_NOISE_PHRASES: tuple[str, ...] = (
    "our team",
    "careers",
    "hiring",
    "open positions",
    "job ",
    "jobs",
    "document management",
    "baby ",
    "made simple",
    "into your routine",
    "newsletter",
    "subscribe to",
    "pricing",
    "contact sales",
    "book a demo",
    "request a demo",
)

NEWSLETTER_FORM_TOKENS: tuple[str, ...] = (
    "newsletter",
    "subscribe",
    "mailing list",
    "weekly digest",
    "daily digest",
    "get updates",
    "email updates",
    "stay updated",
    "join our list",
)

IGNORED_SELECT_TOKENS: tuple[str, ...] = (
    "lang", "language", "locale", "hl", "currency", "sort", "order", "per_page", "filter", "theme", "country_code",
)


def detect_human_verification_gate(
    html_text: str,
    page_url: str = "",
    page_title: str = "",
    dom_snapshot: Optional[Dict[str, Any]] = None,
    allow_oauth_consent: bool = False,
    expected_email: str = "",
) -> Dict[str, Any]:
    """Detect active CAPTCHAs, Cloudflare interstitials, external SSO walls, passkeys, and OTP prompts."""
    url_low = (page_url or "").lower()
    host_low = (urlsplit(url_low).hostname or "").lower()
    is_sso_host = False
    for sso in EXTERNAL_SSO_LOGIN_HOSTS:
        if "/" in sso:
            sso_host, sso_path = sso.split("/", 1)
            if (host_low == sso_host or host_low.endswith("." + sso_host)) and f"/{sso_path}" in urlsplit(url_low).path.lower():
                is_sso_host = True
                break
        elif host_low == sso or host_low.endswith("." + sso):
            is_sso_host = True
            break

    if is_sso_host:
        # Only allow auto-clicking Google account chooser/consent when explicitly permitted for this site
        if allow_oauth_consent and "accounts.google.com" in host_low and dom_snapshot is not None:
            snap_fields = dom_snapshot.get("fields") or []
            snap_btns = (dom_snapshot.get("buttons") or []) + (dom_snapshot.get("links") or [])
            has_pwd_input = any(str(f.get("type") or "").lower() == "password" for f in snap_fields)
            em_low = str(expected_email or "").strip().lower()
            email_choices = [b for b in snap_btns if "@" in str(b.get("text") or "")]
            if email_choices:
                if em_low:
                    matched_email = any(em_low in str(b.get("text") or "").lower() for b in email_choices)
                    if matched_email and not has_pwd_input:
                        return {"gated": False, "gate_type": None, "reason": ""}
                elif not has_pwd_input:
                    return {"gated": False, "gate_type": None, "reason": ""}
            else:
                has_consent = any(
                    str(b.get("text") or "").strip().lower() in ("continue", "allow", "confirm", "next")
                    for b in snap_btns
                )
                if has_consent and not has_pwd_input:
                    return {"gated": False, "gate_type": None, "reason": ""}
        return {
            "gated": True,
            "gate_type": "SSO_LOGIN_WALL",
            "reason": f"External SSO login/consent required ({host_low or url_low[:40]})",
        }
    if any(ch in url_low for ch in ("/.stile/challenge", "/challenge/verify", "cf-chl-bypass", "/cdn-cgi/challenge")):
        return {
            "gated": True,
            "gate_type": "ANTI_BOT",
            "reason": "Anti-bot verification challenge active",
        }

    title_low = (page_title or "").lower()
    for tok, msg in HUMAN_GATE_TITLE_MARKERS:
        if tok in title_low:
            return {"gated": True, "gate_type": "ANTI_BOT", "reason": msg}

    if dom_snapshot is not None:
        vis_cap = dom_snapshot.get("visible_captcha_reason")
        captcha_solved = bool(dom_snapshot.get("captcha_solved"))
        if vis_cap and not (captcha_solved and "image challenge" not in str(vis_cap).lower()):
            return {"gated": True, "gate_type": "CAPTCHA", "reason": str(vis_cap)}
        vis_text = str(dom_snapshot.get("visible_text_sample") or "").lower()
        has_otp_inputs = bool(dom_snapshot.get("has_otp_inputs"))
        if has_otp_inputs:
            return {
                "gated": True,
                "gate_type": "OTP_OR_EMAIL_VERIFY",
                "reason": "OTP / Verification code input active — enter code in Chrome",
            }
        is_2fa_promo_banner = _is_2fa_promo_banner(vis_text)
        if not (is_2fa_promo_banner or is_logged_in_screen(dom_snapshot, page_url=page_url)):
            for otp_tok in OTP_TEXT_MARKERS:
                if otp_tok in vis_text:
                    return {
                        "gated": True,
                        "gate_type": "OTP_OR_EMAIL_VERIFY",
                        "reason": f"Verification code / email confirmation required ('{otp_tok}')",
                    }
        err_joined = " ".join(str(e).lower() for e in (dom_snapshot.get("validation_errors") or []))
        for pk_tok in PASSKEY_UNSUPPORTED_MARKERS:
            if pk_tok in vis_text:
                return {
                    "gated": True,
                    "gate_type": "MFA_OR_PASSKEY",
                    "reason": f"Passkey / WebAuthn authentication requires user action ('{pk_tok}')",
                }
        for cap_tok in CAPTCHA_TEXT_MARKERS:
            if (cap_tok in vis_text or cap_tok in err_joined) and not captcha_solved:
                return {
                    "gated": True,
                    "gate_type": "CAPTCHA",
                    "reason": f"Manual robot verification required ('{cap_tok}')",
                }
        return {"gated": False, "gate_type": None, "reason": ""}

    html_low = (html_text or "")[:250_000].lower()
    for tok, msg in HUMAN_GATE_WIDGET_MARKERS:
        if tok in html_low:
            return {"gated": True, "gate_type": "CAPTCHA", "reason": msg}

    for otp_tok in OTP_TEXT_MARKERS:
        if otp_tok in html_low:
            return {
                "gated": True,
                "gate_type": "OTP_OR_EMAIL_VERIFY",
                "reason": f"Manual verification required ('{otp_tok}')",
            }

    return {"gated": False, "gate_type": None, "reason": ""}


def _field_descriptor(field: Dict[str, Any]) -> str:
    parts = [
        str(field.get("name") or ""),
        str(field.get("id") or ""),
        str(field.get("placeholder") or ""),
        str(field.get("label") or ""),
        str(field.get("aria_label") or ""),
        str(field.get("autocomplete") or ""),
    ]
    return " ".join(parts).lower()


def _is_2fa_promo_banner(vis_text_low: str) -> bool:
    """Return True when 2FA text is a security-setup promo banner on a dashboard, not an active OTP prompt."""
    return any(
        promo in vis_text_low
        for promo in (
            "secure your account with two-factor",
            "adding an additional layer of security",
            "enable two-factor",
            "set up two-factor",
            "turn on two-factor",
        )
    )


def classify_auth_screen(dom_snapshot: Dict[str, Any], page_url: str = "", http_status: int = 200) -> str:
    """
    Accurately classify whether the current page is:
      - `RATE_LIMITED`: HTTP 429 or rate-limit interstitial
      - `ACCESS_DENIED`: HTTP 403 or access-denied block page
      - `MFA_OTP`: OTP / 2FA verification prompt
      - `UNSUPPORTED_AUTH`: Passkey / WebAuthn / unsupported flow
      - `EMAIL_VERIFICATION`: Check-your-inbox / resend verification screen
      - `PASSWORD_RESET`: Forgot / reset password screen
      - `LOGGED_IN`: Authenticated dashboard/settings with multi-signal evidence
      - `LOGIN`: Login / Sign-in form
      - `SIGNUP`: Registration / Create Account form
      - `AUTH_EMAIL_STEP`: Email-first multi-step auth screen
      - `SUBMISSION_FORM`: Public listing / directory / comment / contact form
      - `LANDING`: Navigation page without forms
    """
    fields = dom_snapshot.get("fields") or []
    buttons = dom_snapshot.get("buttons") or []
    links = dom_snapshot.get("links") or []
    url_low = (page_url or "").lower()
    title_low = str(dom_snapshot.get("page_title") or "").lower()
    h1_low = str(dom_snapshot.get("h1") or "").lower()
    vis_low = str(dom_snapshot.get("visible_text_sample") or "").lower()
    head_vis = f"{title_low} {h1_low} {vis_low[:700]}"

    if http_status == 429 or (
        any(tok in head_vis for tok in RATE_LIMIT_MARKERS) and not any(str(f.get("type") or "").lower() == "password" for f in fields)
    ):
        return "RATE_LIMITED"

    if http_status == 403 or any(tok in f"{title_low} {h1_low}" for tok in ACCESS_DENIED_MARKERS) or (
        any(tok in vis_low[:500] for tok in ACCESS_DENIED_MARKERS) and not fields
    ):
        return "ACCESS_DENIED"

    pwd_fields = [
        f for f in fields
        if str(f.get("type") or "").lower() == "password"
        or "password" in _field_descriptor(f)
        or "passwd" in _field_descriptor(f)
    ]
    email_fields = [
        f for f in fields
        if str(f.get("type") or "").lower() == "email"
        or "email" in _field_descriptor(f)
        or "e-mail" in _field_descriptor(f)
        or str(f.get("autocomplete") or "").lower() in ("email", "username")
    ]
    url_fields = [
        f for f in fields
        if str(f.get("type") or "").lower() == "url"
        or any(k in _field_descriptor(f) for k in ("website", "homepage", "site_url", "web_url"))
    ]

    if dom_snapshot.get("has_otp_inputs") or (
        not _is_2fa_promo_banner(vis_low[:1200]) and any(tok in vis_low[:1200] for tok in OTP_TEXT_MARKERS)
    ):
        return "MFA_OTP"

    if not pwd_fields and any(tok in vis_low[:1200] for tok in PASSKEY_UNSUPPORTED_MARKERS):
        return "UNSUPPORTED_AUTH"

    if not pwd_fields and any(tok in vis_low[:1200] for tok in EMAIL_VERIFICATION_SENT_MARKERS):
        return "EMAIL_VERIFICATION"

    is_reset_url = any(k in url_low for k in ("/forgot-password", "/reset-password", "/password/reset", "/forgot_password", "/recover"))
    if is_reset_url or (any(tok in f"{title_low} {h1_low}" for tok in PASSWORD_RESET_MARKERS) and len(pwd_fields) <= 1):
        return "PASSWORD_RESET"

    btn_texts = [str(b.get("text") or "").lower().strip() for b in buttons]
    lnk_texts = [str(l.get("text") or "").lower().strip() for l in links]
    nav_items = btn_texts + lnk_texts
    has_logout_signal = any(tok in item for item in nav_items for tok in ("log out", "logout", "sign out", "signout"))
    has_auth_path = any(p in url_low for p in ("/dashboard", "/account", "/profile", "/settings", "/wp-admin", "/my-account"))
    has_strong_profile_nav = any(
        tok in item
        for item in nav_items
        for tok in ("edit profile", "account details", "account settings", "profile settings", "publish an ad", "post free ad")
    )
    has_unauth_login_cta = any(item in ("log in", "login", "sign in", "signin") for item in nav_items)

    if not pwd_fields and (
        has_logout_signal
        or (has_auth_path and has_strong_profile_nav and not has_unauth_login_cta)
    ):
        return "LOGGED_IN"

    if url_fields and not pwd_fields:
        return "SUBMISSION_FORM"

    head_blob = f"{url_low} {title_low} {h1_low}"
    is_explicit_login_url = any(
        k in url_low for k in ("/login", "/signin", "/sign-in", "login.php", "signin.php", "#login", "#signin", "#sign-in")
    )
    is_explicit_signup_url = any(
        k in url_low for k in ("/register", "/signup", "/sign-up", "create-account", "registration", "register.php", "#register", "#signup", "#sign-up")
    )

    # Scope submit-button signup/login inspection to the active <form> containing pwd_fields[0]
    # so navbar "Register" / "Sign up" buttons don't hijack dedicated `/login` forms.
    pwd_form_idx = pwd_fields[0].get("form_idx") if pwd_fields else None
    scoped_btns = [b for b in buttons if pwd_form_idx is not None and b.get("form_idx") == pwd_form_idx] or buttons

    has_signup_cues = (
        len(pwd_fields) >= 2
        or any(f for f in fields if "new-password" in str(f.get("autocomplete") or "").lower())
        or is_explicit_signup_url
        or any(k in f"{title_low} {h1_low}" for k in ("sign up", "signup", "register", "create account", "create your account"))
        or any(
            k in str(b.get("text") or "").lower()
            for b in scoped_btns
            for k in ("create account", "sign up", "signup", "register")
        )
    )
    has_login_cues = (
        len(pwd_fields) >= 1
        and (
            any(f for f in fields if "current-password" in str(f.get("autocomplete") or "").lower())
            or is_explicit_login_url
            or any(k in head_blob for k in ("login", "log-in", "log in", "signin", "sign-in", "sign in"))
            or any("forgot" in str(l.get("text") or "").lower() for l in links)
            or any(str(b.get("text") or "").lower().strip() in ("log in", "login", "sign in", "signin") for b in scoped_btns)
        )
    )

    if pwd_fields and is_explicit_login_url and not is_explicit_signup_url and (
        len(pwd_fields) == 1 or "#" in url_low or any(f for f in fields if "current-password" in str(f.get("autocomplete") or "").lower())
    ):
        return "LOGIN"
    if has_login_cues and not has_signup_cues:
        return "LOGIN"
    if pwd_fields and has_signup_cues:
        return "SIGNUP"
    if len(pwd_fields) == 1:
        return "LOGIN" if "forgot" in vis_low or "log in" in vis_low else "SIGNUP"
    # Ignore newsletter/mailing-list footer email boxes unless URL is an explicit auth route
    is_auth_route = any(k in url_low for k in ("login", "signin", "sign-in", "signup", "sign-up", "register", "auth"))
    non_search_fields = [
        f for f in fields
        if str(f.get("type") or "").lower() not in ("hidden", "submit", "button", "search")
    ]
    if email_fields and not url_fields:
        # Logged-in account settings pages (/web/account, /settings, /profile) with 3+ profile fields are NOT multi-step auth!
        if not is_auth_route and (len(non_search_fields) >= 3 or any(k in url_low for k in ("/account", "/settings", "/profile"))):
            return "SUBMISSION_FORM"
        if len(non_search_fields) == 1 and not is_auth_route:
            em_desc = _field_descriptor(email_fields[0])
            em_fi = email_fields[0].get("form_idx")
            form_btn_blob = " ".join(
                str(b.get("text") or "").lower()
                for b in buttons
                if em_fi is None or b.get("form_idx") == em_fi
            )
            if (
                any(nt in em_desc for nt in NEWSLETTER_FORM_TOKENS)
                or any(nt in form_btn_blob for nt in NEWSLETTER_FORM_TOKENS)
            ):
                return "LANDING"
        return "AUTH_EMAIL_STEP"
    if fields:
        # Ignore standalone search/keyword filter bars on landing pages
        meaningful_non_search = [
            f for f in non_search_fields
            if not re.search(r"\b(?:search|query|keyword|keywords|filter|site-search|lookup)\b", _field_descriptor(f))
        ]
        if meaningful_non_search:
            return "SUBMISSION_FORM"
    return "LANDING"


def classify_auth_screen_detailed(
    dom_snapshot: Dict[str, Any],
    page_url: str = "",
    http_status: int = 200,
) -> Dict[str, Any]:
    """
    Constrained auth-flow classifier returning structured JSON with:
      flow, confidence (0.0-1.0), tier ('high'|'medium'|'low'),
      evidence, requires_human, and unknowns.
    """
    flow = classify_auth_screen(dom_snapshot, page_url=page_url, http_status=http_status)
    fields = dom_snapshot.get("fields") or []
    buttons = dom_snapshot.get("buttons") or []
    links = dom_snapshot.get("links") or []
    url_low = (page_url or "").lower()
    title_low = str(dom_snapshot.get("page_title") or "").lower()
    h1_low = str(dom_snapshot.get("h1") or "").lower()
    vis_low = str(dom_snapshot.get("visible_text_sample") or "").lower()

    evidence: List[str] = []
    unknowns: List[str] = []
    confidence = 0.65

    pwd_fields = [f for f in fields if str(f.get("type") or "").lower() == "password" or "password" in _field_descriptor(f)]
    email_fields = [f for f in fields if str(f.get("type") or "").lower() == "email" or "email" in _field_descriptor(f)]
    nav_items = [str(x.get("text") or "").lower().strip() for x in (buttons + links)]

    if flow in ("RATE_LIMITED", "ACCESS_DENIED", "MFA_OTP", "UNSUPPORTED_AUTH", "EMAIL_VERIFICATION", "PASSWORD_RESET"):
        confidence = 0.94 if http_status in (403, 429) or dom_snapshot.get("has_otp_inputs") else 0.88
        evidence.append(f"detected_{flow.lower()}")
        requires_human = True
    elif flow == "LOGGED_IN":
        requires_human = False
        score = 0.60
        if any(tok in item for item in nav_items for tok in ("log out", "logout", "sign out", "signout")):
            score += 0.25
            evidence.append("logout_control_visible")
        if any(p in url_low for p in ("/dashboard", "/account", "/profile", "/settings", "/wp-admin", "/my-account")):
            score += 0.10
            evidence.append("authenticated_url_path")
        if not pwd_fields:
            score += 0.05
            evidence.append("no_password_form")
        confidence = min(0.98, round(score, 2))
    elif flow == "LOGIN":
        requires_human = False
        score = 0.55
        if pwd_fields:
            score += 0.15
            evidence.append("visible_password_input")
        if email_fields:
            score += 0.10
            evidence.append("visible_email_or_username_input")
        if any(k in url_low for k in ("/login", "/signin", "/sign-in")):
            score += 0.12
            evidence.append("explicit_login_url")
        if any(k in f"{title_low} {h1_low}" for k in ("login", "log in", "sign in")):
            score += 0.05
            evidence.append("login_heading")
        if len(pwd_fields) >= 2:
            score -= 0.18
            unknowns.append("multiple_password_fields_on_login_route")
        confidence = max(0.35, min(0.96, round(score, 2)))
    elif flow == "SIGNUP":
        requires_human = False
        score = 0.55
        if len(pwd_fields) >= 2 or any("new-password" in str(f.get("autocomplete") or "").lower() for f in fields):
            score += 0.20
            evidence.append("signup_password_structure")
        elif pwd_fields:
            score += 0.10
            evidence.append("visible_password_input")
        if email_fields:
            score += 0.10
            evidence.append("visible_email_input")
        if any(k in url_low for k in ("/register", "/signup", "/sign-up", "registration")):
            score += 0.12
            evidence.append("explicit_signup_url")
        if not any(str(b.get("type") or "").lower() == "submit" or any(k in str(b.get("text") or "").lower() for k in ("register", "sign up", "create")) for b in buttons):
            score -= 0.12
            unknowns.append("no_clear_signup_submit_button")
        confidence = max(0.35, min(0.96, round(score, 2)))
    elif flow == "AUTH_EMAIL_STEP":
        requires_human = False
        confidence = 0.82 if email_fields else 0.65
        if email_fields:
            evidence.append("email_only_step")
    elif flow == "SUBMISSION_FORM":
        requires_human = False
        confidence = 0.86 if fields else 0.60
        if fields:
            evidence.append("submission_form_fields_present")
    else:
        requires_human = False
        if not fields and not buttons and not links:
            confidence = 0.45
            unknowns.append("empty_dom_snapshot")
        elif any(k in url_low for k in ("/login", "/signin", "/register", "/signup")) and not fields:
            confidence = 0.60
            unknowns.append("auth_route_without_visible_inputs")
        else:
            confidence = 0.78
            evidence.append("landing_navigation_page")

    if any(tok in vis_low[:500] for tok in ("just a moment", "security verification")) and not requires_human:
        confidence = min(confidence, 0.50)
        unknowns.append("possible_interstitial_text")

    tier = "high" if confidence >= 0.80 else ("medium" if confidence >= 0.55 else "low")
    return {
        "flow": flow,
        "confidence": confidence,
        "tier": tier,
        "evidence": evidence,
        "requires_human": requires_human,
        "unknowns": unknowns,
    }


def is_logged_in_screen(dom_snapshot: Dict[str, Any], page_url: str = "") -> bool:
    return classify_auth_screen(dom_snapshot, page_url=page_url) == "LOGGED_IN"


def classify_login_error(err_blob: str, http_status: int = 200) -> str:
    """
    Classify login error feedback without conflating wrong password / invalid email /
    locked account / rate limit with missing-account signup triggers.
    Returns one of:
      RATE_LIMITED, ACCESS_DENIED, ACCOUNT_LOCKED, WRONG_PASSWORD,
      INVALID_EMAIL, ACCOUNT_NOT_FOUND, UNKNOWN_ERROR
    """
    low = (err_blob or "").lower()
    if http_status == 429 or any(tok in low for tok in RATE_LIMIT_MARKERS):
        return "RATE_LIMITED"
    if http_status == 403 or any(tok in low for tok in ACCESS_DENIED_MARKERS):
        return "ACCESS_DENIED"
    if any(tok in low for tok in ACCOUNT_LOCKED_MARKERS):
        return "ACCOUNT_LOCKED"
    if any(tok in low for tok in WRONG_PASSWORD_MARKERS):
        return "WRONG_PASSWORD"
    if any(tok in low for tok in INVALID_EMAIL_MARKERS):
        return "INVALID_EMAIL"
    if any(tok in low for tok in LOGIN_TO_SIGNUP_ERROR_MARKERS):
        return "ACCOUNT_NOT_FOUND"
    return "UNKNOWN_ERROR"


def analyze_page_error_and_action(
    err_blob: str,
    auth_screen: str = "",
    http_status: int = 200,
) -> Dict[str, str]:
    """
    Interpret visible page/form errors and return the exact recovery action:
      - `SWITCH_TO_LOGIN` / `SWITCH_TO_SIGNUP`
      - `RETRY_NEW_USERNAME`
      - `RETRY_URL_FORMAT`
      - `PAUSE_PASSWORD_POLICY` / `PAUSE_WRONG_PASSWORD` / `PAUSE_REQUIRED_FIELD`
      - `PAUSE_RATE_LIMIT` / `PAUSE_ACCESS_DENIED` / `PAUSE_LOCKED` / `PAUSE_CAPTCHA`
      - `NONE`
    """
    low = (err_blob or "").lower()
    err_kind = classify_login_error(low, http_status=http_status)
    if err_kind == "RATE_LIMITED":
        return {"action": "PAUSE_RATE_LIMIT", "reason": "Rate limit detected on page"}
    if err_kind == "ACCESS_DENIED":
        return {"action": "PAUSE_ACCESS_DENIED", "reason": "Access denied (HTTP 403 / firewall)"}
    if err_kind == "ACCOUNT_LOCKED":
        return {"action": "PAUSE_LOCKED", "reason": "Account is locked or suspended"}
    if auth_screen == "LOGIN" and err_kind in ("WRONG_PASSWORD", "INVALID_EMAIL"):
        return {"action": "PAUSE_WRONG_PASSWORD", "reason": f"Login rejected ({err_kind})"}
    if auth_screen == "LOGIN" and err_kind == "ACCOUNT_NOT_FOUND":
        return {"action": "SWITCH_TO_SIGNUP", "reason": "Account not found on login; switching to signup"}
    if auth_screen == "SIGNUP" and any(w in low for w in SIGNUP_TO_LOGIN_ERROR_MARKERS):
        return {"action": "SWITCH_TO_LOGIN", "reason": "Email already registered; switching to login"}
    if any(tok in low for tok in CAPTCHA_TEXT_MARKERS):
        return {"action": "PAUSE_CAPTCHA", "reason": "CAPTCHA verification error on page"}
    if re.search(r"(?:username|user name|handle).{0,32}(?:taken|exists|unavailable|in use|already|registered)", low) or any(
        tok in low for tok in ("choose another username", "handle is taken", "username already")
    ):
        return {"action": "RETRY_NEW_USERNAME", "reason": "Username already taken; trying alternate handle"}
    if any(tok in low for tok in ("password must", "password should", "password requires", "uppercase", "lowercase", "special character", "at least 8", "at least 6", "too short", "weak password")):
        return {"action": "PAUSE_PASSWORD_POLICY", "reason": "Site password policy not met; update password in Campaign Kit"}
    if any(tok in low for tok in ("valid url", "invalid url", "include http", "must start with http", "enter a valid website")):
        return {"action": "RETRY_URL_FORMAT", "reason": "Website URL format rejected by form"}
    if any(tok in low for tok in ("is required", "field is required", "cannot be blank", "cannot be empty", "please fill out", "this field is mandatory")):
        return {"action": "PAUSE_REQUIRED_FIELD", "reason": "A required form field is missing or incomplete"}
    return {"action": "NONE", "reason": ""}


def verify_login_outcome(
    before_url: str,
    after_url: str,
    before_snap: Dict[str, Any],
    after_snap: Dict[str, Any],
    http_status: int = 200,
    expected_email: str = "",
    expected_username: str = "",
) -> Dict[str, Any]:
    """
    Multi-signal login outcome verification.
    Never declares AUTHENTICATED solely because a password field disappeared or
    hidden/script text matched; verifies expected account identity when visible;
    returns AUTHENTICATED, FAILED, or UNCERTAIN.
    """
    after_vis = str(after_snap.get("visible_text_sample") or "").lower()
    after_errs = [str(e) for e in (after_snap.get("validation_errors") or []) if str(e).strip()]
    err_blob = (" ".join(after_errs) + " " + after_vis[:1200]).lower()
    err_kind = classify_login_error(err_blob, http_status=http_status)

    if err_kind in ("RATE_LIMITED", "ACCESS_DENIED", "ACCOUNT_LOCKED", "WRONG_PASSWORD", "INVALID_EMAIL", "ACCOUNT_NOT_FOUND"):
        return {"outcome": "FAILED", "reason": err_kind, "signals": []}

    after_screen = classify_auth_screen(after_snap, page_url=after_url, http_status=http_status)
    if after_screen in ("RATE_LIMITED", "ACCESS_DENIED"):
        return {"outcome": "FAILED", "reason": after_screen, "signals": []}
    if after_screen in ("MFA_OTP", "EMAIL_VERIFICATION", "PASSWORD_RESET"):
        return {"outcome": "UNCERTAIN", "reason": f"Intermediate screen: {after_screen}", "signals": [after_screen]}

    signals: List[str] = []
    if after_url.split("#")[0].rstrip("/") != before_url.split("#")[0].rstrip("/"):
        signals.append("url_transition")

    after_fields = after_snap.get("fields") or []
    had_pwd = any(str(f.get("type") or "").lower() == "password" for f in (before_snap.get("fields") or []))
    has_pwd_now = any(str(f.get("type") or "").lower() == "password" for f in after_fields)
    if had_pwd and not has_pwd_now and after_screen != "LOGIN":
        signals.append("login_form_disappeared")

    if after_screen == "LOGGED_IN":
        signals.append("logged_in_nav")

    buttons = after_snap.get("buttons") or []
    links = after_snap.get("links") or []
    nav_items = [str(x.get("text") or "").lower().strip() for x in (buttons + links)]
    if any(tok in item for item in nav_items for tok in ("log out", "logout", "sign out", "signout")):
        signals.append("logout_control_visible")

    em_low = str(expected_email or "").strip().lower()
    un_low = str(expected_username or "").strip().lower()
    nav_and_vis = (" ".join(nav_items) + " " + after_vis[:1500]).lower()
    if em_low or un_low:
        identity_matched = (bool(em_low) and em_low in nav_and_vis) or (bool(un_low) and len(un_low) >= 3 and un_low in nav_and_vis)
        if identity_matched:
            signals.append("account_identity_matched")
        elif em_low:
            nav_emails = [
                tok
                for item in nav_items
                for tok in re.findall(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", item)
            ]
            if nav_emails and em_low not in nav_emails:
                signals.append("account_identity_mismatch")
                return {
                    "outcome": "UNCERTAIN",
                    "reason": "Authenticated account identity does not match expected project email",
                    "signals": signals,
                }

    if "logged_in_nav" in signals and ("logout_control_visible" in signals or "url_transition" in signals or "login_form_disappeared" in signals or "account_identity_matched" in signals):
        return {"outcome": "AUTHENTICATED", "reason": "Multi-signal auth verified", "signals": signals}

    if len(signals) >= 2 and ("logout_control_visible" in signals or "account_identity_matched" in signals):
        return {"outcome": "AUTHENTICATED", "reason": "Multi-signal auth verified", "signals": signals}

    if after_errs or has_pwd_now:
        return {"outcome": "FAILED", "reason": after_errs[0] if after_errs else "Login form still present", "signals": signals}

    return {"outcome": "UNCERTAIN", "reason": "Insufficient independent auth evidence", "signals": signals}


def detect_platform_family(dom_snapshot: Dict[str, Any], page_url: str = "") -> str:
    """Identify common forum / classifieds / CMS / Web 2.0 platform families for Phase-2 navigation."""
    url_low = (page_url or "").lower()
    vis_low = str(dom_snapshot.get("visible_text_sample") or "").lower()
    links_blob = " ".join(str(l.get("href") or "").lower() for l in (dom_snapshot.get("links") or []))
    combo = f"{url_low} {vis_low[:1500]} {links_blob}"

    if "/account/account-details" in combo or "xenforo" in combo or "threads/" in combo:
        return "xenforo"
    if "ucp.php" in combo or "phpbb" in combo:
        return "phpbb"
    if "wp-login" in combo or "wp-admin" in combo or "wp-content" in combo:
        return "wordpress"
    if "item/new" in combo or "osclass" in combo or "oc-content" in combo:
        return "osclass"
    if any(k in combo for k in ("post free ad", "publish an ad", "classified", "/post-ad", "freeads")):
        return "classifieds"
    if any(k in url_low for k in ("medium.com", "substack.com", "wikidot.com", "livejournal.com", "mn.co", "writeupcafe.com")):
        return "web2_blog"
    return "generic"


def generate_contextual_response(
    project_kit: Dict[str, Any],
    page_title: str,
    page_h1: str,
    submission_type: str,
) -> str:
    topic = (page_h1 or page_title or "this guide").strip()[:110]
    brand = project_kit.get("brand_name") or "our team"
    proj_url = project_kit.get("project_url") or ""
    short_bio = project_kit.get("short_bio") or ""

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            prompt = (
                f"Write a concise, genuine, non-spammy 2-3 sentence {submission_type} contribution "
                f"about '{topic}'. Add practical value. Author context: {brand} ({short_bio}). "
                f"No hashtags or promotional hype."
            )
            resp = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=6.0,
            )
            if resp.status_code == 200:
                candidates = (resp.json() or {}).get("candidates") or []
                if candidates:
                    parts = ((candidates[0].get("content") or {}).get("parts") or [])
                    if parts and parts[0].get("text"):
                        return str(parts[0]["text"]).strip()[:600]
        except Exception as exc:
            logger.debug(f"Gemini contextual response fallback: {exc}")

    if submission_type == "Guest Posting":
        return (
            f"Hi Editorial Team, enjoyed reading '{topic}'. "
            f"At {brand} ({proj_url}), we publish original research and actionable guides — "
            f"we would love to contribute a fresh guest article for your audience. {short_bio}"
        )[:550]

    return (
        f"Great breakdown on {topic}. Applying structured execution and measuring real outcomes "
        f"consistently makes a strong impact — thanks for sharing these practical takeaways."
    )[:450]


def _resolve_dob_or_age_field(
    field: Dict[str, Any],
    desc: str,
    dob_group_seq: int,
    project_kit: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, str]]:
    """Fill DOB/age ONLY when explicitly provided in project_kit — never invent synthetic dates or ages."""
    kit = project_kit or {}
    ftype = str(field.get("type") or "text").lower()
    placeholder = str(field.get("placeholder") or "").lower().strip()
    name_id = (str(field.get("name") or "") + " " + str(field.get("id") or "") + " " + str(field.get("aria_label") or "")).lower()

    dob_val = str(kit.get("birth_date") or kit.get("dob") or "").strip()
    age_val = str(kit.get("age") or "").strip()

    if ftype == "date":
        return {"action": "fill_date", "value": dob_val, "purpose": "birth_date"} if dob_val else None

    is_dob_related = any(k in desc for k in ("birth", "dob", "bday", "birthday", "date of birth"))
    if is_dob_related and dob_val:
        # Support YYYY-MM-DD splitting across 3-box DOB inputs when user explicitly provided birth_date
        parts = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", dob_val)
        max_len = int(field.get("maxlength") or 0)
        if parts:
            yyyy, mm, dd = parts.group(1), parts.group(2), parts.group(3)
            if max_len == 4:
                return {"action": "fill", "value": yyyy, "purpose": "birth_year"}
            if max_len in (1, 2) or ftype == "number":
                val = mm if dob_group_seq == 0 else (dd if dob_group_seq == 1 else yyyy)
                return {"action": "fill", "value": val, "purpose": f"dob_part_{dob_group_seq + 1}"}
        return {"action": "fill", "value": dob_val, "purpose": "birth_date"}

    if (re.search(r"\b(?:age|your_age|user_age)\b", name_id) or any(tok in desc.split() for tok in ("age", "your_age", "user_age"))) and age_val:
        return {"action": "fill", "value": age_val, "purpose": "age"}

    return None


def _match_select_option(options: List[Dict[str, str]], target_text: str, keywords: List[str], desc: str = "") -> Optional[str]:
    if not options:
        return None
    if any(k in desc for k in ("year", "birth_year", "dob_year", "yyyy")):
        for opt in options:
            if "1995" in str(opt.get("value")) or "1995" in str(opt.get("text")):
                return str(opt["value"])
    if any(k in desc for k in ("month", "birth_month", "dob_month")):
        for opt in options:
            v_str = str(opt.get("value") or "").strip()
            t_str = str(opt.get("text") or "").strip().lower()
            if v_str in ("5", "05") or "may" in t_str:
                return v_str
    if any(k in desc for k in ("day", "birth_day", "dob_day")):
        for opt in options:
            if str(opt.get("value") or "").strip() in ("15",):
                return str(opt["value"])

    probes = [target_text.lower()] + [k.lower() for k in keywords if k]
    for opt in options:
        val = str(opt.get("value") or "").strip()
        lbl = str(opt.get("text") or "").strip().lower()
        if not val or lbl in ("select", "choose", "--", "select category", "choose category", "month", "day", "year"):
            continue
        if any(p and (p in lbl or lbl in p) for p in probes):
            return val
    for opt in options:
        val = str(opt.get("value") or "").strip()
        lbl = str(opt.get("text") or "").strip().lower()
        if val and not any(tok in lbl for tok in ("select", "choose", "none", "--", "month", "day", "year")):
            return val
    return None


def _cta_matches_keyword(text_low: str, kw: str) -> bool:
    """Match CTA keyword on word boundaries so 'join' never matches 'Join our team' or unrelated substrings."""
    if not text_low or not kw:
        return False
    pattern = rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])"
    return bool(re.search(pattern, text_low))


def _pick_cta_element(
    buttons: List[Dict[str, Any]],
    links: List[Dict[str, Any]],
    keywords: tuple[str, ...],
    clicked_sigs: Set[str],
) -> Optional[Dict[str, str]]:
    for kw in keywords:
        is_generic_kw = kw in ("join", "get started", "register", "continue")
        for b in buttons:
            txt = str(b.get("text") or "").strip()
            low = txt.lower()
            sel = str(b.get("selector") or "").strip()
            sig = f"btn:{low[:40]}"
            if not sel or not low or sig in clicked_sigs:
                continue
            if len(txt.split()) > (5 if is_generic_kw else 8):
                continue
            if any(oa in low for oa in OAUTH_SKIP_TOKENS):
                continue
            if any(fp in low for fp in FILE_PICKER_TRAP_TOKENS):
                continue
            if any(bad in low for bad in ("cancel", "close", "cookie", "reject", "log out", "logout", "delete")):
                continue
            if any(np in low for np in CTA_NOISE_PHRASES):
                continue
            if _cta_matches_keyword(low, kw):
                return {"kind": "button", "selector": sel, "sig": sig, "label": txt, "href": ""}

        for lnk in links:
            txt = str(lnk.get("text") or "").strip()
            href = str(lnk.get("href") or "").strip()
            txt_low = txt.lower()
            href_low = href.lower()
            combo = f"{txt_low} {href_low}"
            sel = str(lnk.get("selector") or "").strip()
            sig = f"lnk:{href[:80]}"
            if not (sel or href) or sig in clicked_sigs:
                continue
            if len(txt.split()) > (5 if is_generic_kw else 8):
                continue
            if any(oa in combo for oa in OAUTH_SKIP_TOKENS):
                continue
            if any(fp in combo for fp in FILE_PICKER_TRAP_TOKENS):
                continue
            if any(
                bad in combo
                for bad in (
                    "logout", "log-out", "privacy", "terms", "cookie", "javascript:", "career", "/jobs",
                    "support.", "help.", "/hc/", "terms-of-use", "/premium", "/pricing", "/checkout",
                    "/upgrade", "free trial", "#google_vignette", "vignette",
                )
            ):
                continue
            if any(np in combo for np in CTA_NOISE_PHRASES):
                continue
            if _cta_matches_keyword(txt_low, kw) or (len(kw) >= 5 and kw.replace(" ", "") in href_low.replace("-", "").replace("_", "")):
                return {"kind": "link", "selector": sel, "sig": sig, "label": txt or href, "href": href}
    return None


def _pick_city_or_region_link(
    links: List[Dict[str, Any]],
    project_kit: Dict[str, Any],
    clicked_sigs: Set[str],
) -> Optional[Dict[str, str]]:
    """Pick a city/location link when classifieds sites open `?view=selectcity` step before posting an ad."""
    city_pref = str(project_kit.get("city") or "").strip().lower()
    fallback_cities = ("delhi", "mumbai", "bangalore", "jaipur", "alwar", "new york", "london", "all")
    probes = ([city_pref] if city_pref else []) + list(fallback_cities)
    for pref in probes:
        for lnk in links:
            txt = str(lnk.get("text") or "").strip()
            href = str(lnk.get("href") or "").strip()
            sel = str(lnk.get("selector") or "").strip()
            sig = f"lnk:{href[:80]}"
            low = f"{txt} {href}".lower()
            if not (sel or href) or sig in clicked_sigs:
                continue
            if any(k in href.lower() for k in ("cityid=", "city=", "targetview=post", "selectcity")) and pref in low:
                return {"kind": "link", "selector": sel, "sig": sig, "label": txt or pref, "href": href}
    # Second pass: any cityid= link that isn't cityid=0 / reset
    for lnk in links:
        txt = str(lnk.get("text") or "").strip()
        href = str(lnk.get("href") or "").strip()
        sel = str(lnk.get("selector") or "").strip()
        sig = f"lnk:{href[:80]}"
        if not (sel or href) or sig in clicked_sigs or not txt:
            continue
        if ("cityid=" in href.lower() and "cityid=0" not in href.lower()) or "/post" in href.lower():
            return {"kind": "link", "selector": sel, "sig": sig, "label": txt, "href": href}
    return None


def _pick_form_submit_button(
    buttons: List[Dict[str, Any]],
    target_form_idx: Optional[int],
    auth_mode: str,
) -> Optional[str]:
    """
    Pick the exact submit button belonging to `target_form_idx` (never clicking outside promo/nav buttons!).
    """
    if auth_mode == "LOGIN":
        preferred_words = ("log in", "login", "sign in", "signin", "continue", "next", "submit", "enter")
        avoid_words = ("sign up", "register", "create account", "forgot", "cancel", "reset", "search", "logout")
    elif auth_mode == "SIGNUP":
        preferred_words = ("create account", "sign up", "signup", "register", "continue", "join", "submit", "next", "get started")
        avoid_words = ("log in", "login", "sign in", "cancel", "reset", "search", "logout")
    else:
        preferred_words = ("submit", "continue", "save", "publish", "post", "update", "add listing", "add url", "next", "send", "done")
        avoid_words = ("cancel", "reset", "search", "delete", "logout", "log out", "back", "log in", "sign in")

    scoped_buttons = [b for b in buttons if target_form_idx is not None and b.get("form_idx") == target_form_idx]
    candidate_pools = [scoped_buttons, buttons] if scoped_buttons else [buttons]

    for pool in candidate_pools:
        for w in preferred_words:
            for b in pool:
                btxt = str(b.get("text") or "").lower().strip()
                bsel = str(b.get("selector") or "").strip()
                if not bsel:
                    continue
                if any(oa in btxt for oa in OAUTH_SKIP_TOKENS) or any(fp in btxt for fp in FILE_PICKER_TRAP_TOKENS):
                    continue
                if any(bad in btxt for bad in avoid_words):
                    continue
                if w in btxt:
                    return bsel
        for b in pool:
            btxt = str(b.get("text") or "").lower().strip()
            if str(b.get("type") or "").lower() == "submit" and not any(oa in btxt for oa in OAUTH_SKIP_TOKENS):
                if not any(bad in btxt for bad in avoid_words):
                    return str(b.get("selector") or "").strip()
    return None


def _pick_google_oauth_cta(
    buttons: List[Dict[str, Any]],
    links: List[Dict[str, Any]],
    clicked_sigs: Set[str],
    allow_oauth: bool = True,
) -> Optional[Dict[str, str]]:
    """Find 'Continue with Google' / 'Sign in with Google' button or link when Google OAuth mode is active."""
    if not allow_oauth:
        return None
    for kw in GOOGLE_OAUTH_CTAS:
        for b in buttons:
            txt = str(b.get("text") or "").strip()
            low = txt.lower()
            sel = str(b.get("selector") or "").strip()
            sig = f"btn:{low[:40]}"
            if sel and low and sig not in clicked_sigs and kw in low:
                return {"kind": "button", "selector": sel, "sig": sig, "label": txt, "href": ""}
        for lnk in links:
            txt = str(lnk.get("text") or "").strip()
            href = str(lnk.get("href") or "").strip()
            combo = f"{txt} {href}".lower()
            sel = str(lnk.get("selector") or "").strip()
            sig = f"lnk:{href[:80]}"
            if (sel or href) and sig not in clicked_sigs and (
                kw in txt.lower()
                or "accounts.google.com/o/oauth" in combo
                or "/auth/google" in combo
                or "/oauth/google" in combo
                or "provider=google" in combo
            ):
                return {"kind": "link", "selector": sel, "sig": sig, "label": txt or "Continue with Google", "href": href}
    return None


def plan_form_actions(
    dom_snapshot: Dict[str, Any],
    project_kit: Dict[str, Any],
    submission_type: str,
    already_registered: bool = False,
    clicked_signatures: Optional[Set[str]] = None,
    username_attempt: int = 0,
    page_url: str = "",
    force_auth_switch: str = "",
    prefer_google_oauth: bool = False,
    http_status: int = 200,
    learned_playbook: Optional[Dict[str, Any]] = None,
    backlink_strategy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Form-scoped planner prioritizing accurate Login & Signup using user's provided
    Email & Password (or explicitly permitted Google OAuth), then profile/bio/backlink submission.
    """
    clicked_sigs = clicked_signatures or set()
    blocked_sels = {str(s).strip() for s in ((learned_playbook or {}).get("blocked_selectors") or []) if str(s).strip()}
    fields: List[Dict[str, Any]] = dom_snapshot.get("fields") or []
    buttons: List[Dict[str, Any]] = [
        b for b in (dom_snapshot.get("buttons") or [])
        if str(b.get("selector") or "").strip() not in blocked_sels
    ]
    links: List[Dict[str, Any]] = [
        l for l in (dom_snapshot.get("links") or [])
        if str(l.get("selector") or "").strip() not in blocked_sels
    ]
    page_title = str(dom_snapshot.get("page_title") or "")
    page_h1 = str(dom_snapshot.get("h1") or "")
    url_low = (page_url or "").lower()
    email = str(project_kit.get("contact_email") or "").strip()
    google_oauth_permitted = bool(prefer_google_oauth and project_kit.get("permit_google_oauth", True))

    # Auto-handle Google OAuth Account Chooser & Consent screens ONLY when explicitly permitted for this site
    if google_oauth_permitted and "accounts.google.com" in url_low and not any(str(f.get("type") or "").lower() == "password" for f in fields):
        em_low = email.lower()
        vis_sample_low = str(dom_snapshot.get("visible_text_sample") or "").lower()
        # If a Consent / "You're signing back in" screen already has Continue/Allow/Confirm AND our project email
        # is selected (or no email-chooser cards are shown), click Continue/Allow/Confirm FIRST instead of clicking
        # the already-selected email dropdown pill.
        has_expected_or_no_other_email = (not em_low) or (em_low in vis_sample_low) or any(
            em_low in str(el.get("text") or "").lower() for el in (buttons + links)
        )
        if has_expected_or_no_other_email:
            for b in buttons:
                btxt = str(b.get("text") or "").strip()
                bsel = str(b.get("selector") or "").strip()
                sig = f"btn:{btxt.lower()[:40]}"
                if bsel and btxt.lower() in ("continue", "allow", "confirm") and sig not in clicked_sigs:
                    return {
                        "mode": "CLICK_ELEMENT",
                        "auth_screen": "GOOGLE_OAUTH_CONSENT",
                        "fills": [],
                        "target": {"kind": "button", "selector": bsel, "sig": sig, "label": btxt, "href": ""},
                        "nav_selector": bsel,
                        "nav_href": "",
                    }
        for el_kind, elems in (("button", buttons), ("link", links)):
            for el in elems:
                txt = str(el.get("text") or "").strip()
                href = str(el.get("href") or "").strip()
                sel = str(el.get("selector") or "").strip()
                sig = f"{el_kind[:3]}:{(href or txt)[:60].lower()}"
                if not (sel or href) or sig in clicked_sigs:
                    continue
                if em_low and em_low in txt.lower():
                    return {
                        "mode": "CLICK_ELEMENT",
                        "auth_screen": "GOOGLE_OAUTH_CHOOSER",
                        "fills": [],
                        "target": {"kind": el_kind, "selector": sel, "sig": sig, "label": txt, "href": href},
                        "nav_selector": sel,
                        "nav_href": href,
                    }

    # Only prefer Google OAuth when explicitly enabled and permitted for this site
    if google_oauth_permitted and not already_registered and not any("google" in s.lower() for s in clicked_sigs):
        g_cta = _pick_google_oauth_cta(buttons, links, clicked_sigs, allow_oauth=True)
        if g_cta:
            return {
                "mode": "CLICK_ELEMENT" if g_cta["kind"] == "button" else "CLICK_LINK",
                "auth_screen": "GOOGLE_OAUTH",
                "fills": [],
                "target": g_cta,
                "nav_selector": g_cta["selector"],
                "nav_href": g_cta["href"],
            }

    # If runner requested explicit Signup <-> Login switch after server feedback:
    if force_auth_switch == "TO_LOGIN":
        login_cta = _pick_cta_element(buttons, links, SWITCH_TO_LOGIN_CTAS, clicked_sigs)
        if login_cta:
            return {
                "mode": "CLICK_ELEMENT",
                "auth_screen": "SWITCH_TO_LOGIN",
                "fills": [],
                "target": login_cta,
                "nav_selector": login_cta["selector"],
                "nav_href": login_cta["href"],
            }
    elif force_auth_switch == "TO_SIGNUP":
        signup_cta = _pick_cta_element(buttons, links, SWITCH_TO_SIGNUP_CTAS, clicked_sigs)
        if signup_cta:
            return {
                "mode": "CLICK_ELEMENT",
                "auth_screen": "SWITCH_TO_SIGNUP",
                "fills": [],
                "target": signup_cta,
                "nav_selector": signup_cta["selector"],
                "nav_href": signup_cta["href"],
            }

    auth_screen = classify_auth_screen(dom_snapshot, page_url=page_url, http_status=http_status)
    if auth_screen in ("RATE_LIMITED", "ACCESS_DENIED", "PASSWORD_RESET", "EMAIL_VERIFICATION", "MFA_OTP", "UNSUPPORTED_AUTH"):
        return {
            "mode": "STOP_AUTH_STATE",
            "auth_screen": auth_screen,
            "fills": [],
            "submit_selector": None,
            "reason": f"Detected {auth_screen}; pausing automated form actions.",
        }

    brand = str(project_kit.get("brand_name") or "").strip()
    first_name = str(project_kit.get("first_name") or "").strip()
    last_name = str(project_kit.get("last_name") or "").strip()
    proj_url = str(project_kit.get("project_url") or "").strip()
    email = str(project_kit.get("contact_email") or "").strip()
    base_username = str(project_kit.get("username") or "").replace("_", "").lower()[:15]
    username = f"{base_username}{24 + username_attempt}" if (base_username and username_attempt > 0) else base_username
    # Strictly prefer exact password supplied by user; never fabricate a fallback password!
    user_pwd = str(project_kit.get("signup_password") or "").strip()
    password = user_pwd if (user_pwd and user_pwd != "********") else ""
    short_bio = str(project_kit.get("short_bio") or "").strip()
    long_desc = str(project_kit.get("long_description") or short_bio).strip()
    category = str(project_kit.get("category") or "").strip()
    keywords = list(project_kit.get("anchor_keywords") or [])
    phone = str(project_kit.get("phone") or "").strip()
    address = str(project_kit.get("address") or "").strip()
    city = str(project_kit.get("city") or "").strip()
    country = str(project_kit.get("country") or "").strip()

    # Determine dominant active form_idx matching `auth_screen` (so dual Signup+Login forms pick the right tab!)
    active_form_idx: Optional[int] = None
    form_candidates: Dict[int, List[Dict[str, Any]]] = {}
    for f in fields:
        fi = f.get("form_idx")
        if fi is None:
            continue
        form_candidates.setdefault(int(fi), []).append(f)

    if form_candidates:
        best_score = -999
        for fi, f_list in form_candidates.items():
            f_btns = " ".join(str(b.get("text") or "").lower() for b in buttons if b.get("form_idx") == fi)
            pw_cnt = sum(1 for x in f_list if str(x.get("type") or "").lower() == "password" or "password" in _field_descriptor(x))
            em_cnt = sum(1 for x in f_list if str(x.get("type") or "").lower() == "email" or "email" in _field_descriptor(x))
            url_cnt = sum(1 for x in f_list if str(x.get("type") or "").lower() == "url" or "website" in _field_descriptor(x))
            sc = 0
            if pw_cnt or em_cnt or url_cnt:
                sc += 5
            if auth_screen == "LOGIN":
                if pw_cnt == 1:
                    sc += 10
                elif pw_cnt >= 2:
                    sc -= 10
                if any(k in f_btns for k in ("log in", "login", "sign in", "signin")):
                    sc += 8
                if any(k in f_btns for k in ("sign up", "register", "create account")):
                    sc -= 8
            elif auth_screen == "SIGNUP":
                if pw_cnt >= 2 or any("new-password" in str(x.get("autocomplete") or "").lower() for x in f_list):
                    sc += 10
                elif pw_cnt == 1:
                    sc += 4
                if any(k in f_btns for k in ("sign up", "register", "create account")):
                    sc += 8
                if any(k in f_btns for k in ("log in", "login", "sign in", "signin")) and "register" not in f_btns:
                    sc -= 6
            elif auth_screen == "SUBMISSION_FORM" and url_cnt:
                sc += 10
            if sc > best_score:
                best_score = sc
                active_form_idx = fi

    has_primary_text_input = any(
        (str(f.get("tag") or "").lower() in ("input", "textarea", "contenteditable"))
        and str(f.get("type") or "").lower() not in ("search", "hidden", "submit", "button", "checkbox", "radio", "file")
        and not re.search(r"\b(?:search|query|keyword|keywords|filter|site-search|lookup|newsletter)\b", _field_descriptor(f))
        for f in fields
    )

    if not has_primary_text_input:
        email_cta = _pick_cta_element(buttons, links, EMAIL_EXPAND_CTAS, clicked_sigs)
        if email_cta:
            return {
                "mode": "CLICK_ELEMENT",
                "auth_screen": auth_screen,
                "fills": [],
                "target": email_cta,
                "nav_selector": email_cta["selector"],
                "nav_href": email_cta["href"],
            }

    fills: List[Dict[str, Any]] = []
    pending_selects: List[Dict[str, Any]] = []
    requires_manual_file = False
    requires_consent_approval = False
    missing_required_fields: List[str] = []
    handled_radio_groups: Set[str] = set()
    dob_group_seq = 0
    terms_authorized = bool(project_kit.get("authorize_terms_consent"))

    for f in fields:
        # If there are multiple forms on the page (e.g. newsletter footer vs login form), scope to active_form_idx
        if active_form_idx is not None and f.get("form_idx") is not None and int(f.get("form_idx")) != active_form_idx:
            continue

        selector = str(f.get("selector") or "").strip()
        if not selector:
            continue
        tag = str(f.get("tag") or "input").lower()
        ftype = str(f.get("type") or "text").lower()
        ac = str(f.get("autocomplete") or "").lower()
        desc = _field_descriptor(f)
        cur_val = str(f.get("current_value") or "").strip()

        if any(bad in desc for bad in ("captcha", "turnstile", "honeypot", "hp_", "bot_check", "g-recaptcha", "h-captcha")):
            continue
        if ftype in ("hidden", "submit", "button", "reset", "image", "search"):
            continue
        # Never fill search/keyword search bars or newsletter subscription fields as auth/submission inputs
        if auth_screen == "LANDING" and any(nt in desc for nt in NEWSLETTER_FORM_TOKENS):
            continue
        if re.search(r"\b(?:search|site-search|filter_query|query|lookup|coupon|promo|newsletter)\b", desc):
            continue
        if re.search(r"\b(?:keyword|keywords)\b", desc) and auth_screen in ("LANDING", "SUBMISSION_FORM") and not any(
            str(of.get("type") or "").lower() in ("url", "email", "password") or str(of.get("tag") or "").lower() == "textarea"
            for of in fields
            if of.get("form_idx") == f.get("form_idx")
        ):
            continue

        if ftype == "file":
            accept_low = str(f.get("accept") or "").lower()
            pdf_path = str(project_kit.get("pdf_file_path") or "").strip()
            ppt_path = str(project_kit.get("ppt_file_path") or "").strip()
            generic_path = str(project_kit.get("asset_file_path") or "").strip()

            wants_ppt = any(k in desc for k in ("ppt", "pptx", "powerpoint", "presentation", "slide")) or (
                ".ppt" in accept_low and ".pdf" not in accept_low
            )
            wants_pdf = any(k in desc for k in ("pdf", "document", "ebook", "whitepaper", "brochure")) or (
                ".pdf" in accept_low
            ) or submission_type == "PDF / Doc Submission"

            candidates: List[str] = []
            if wants_ppt:
                candidates = [ppt_path, generic_path]
                if not accept_low or ".pdf" in accept_low:
                    candidates.append(pdf_path)
            elif wants_pdf:
                candidates = [pdf_path, generic_path]
                if not accept_low or ".ppt" in accept_low:
                    candidates.append(ppt_path)
            else:
                candidates = [generic_path, pdf_path, ppt_path]

            chosen_asset = next((c for c in candidates if c and os.path.exists(c)), "")
            if chosen_asset:
                fills.append({"selector": selector, "action": "upload", "value": chosen_asset, "purpose": "file_upload"})
            else:
                requires_manual_file = True
            continue

        # Support native `<input type="checkbox">` AND React `[role="checkbox"]`
        if ftype == "checkbox" or str(f.get("role") or "").lower() == "checkbox":
            if auth_screen == "LOGIN":
                continue
            if bool(f.get("checked")):
                continue
            is_marketing = any(m in desc for m in ("newsletter", "marketing", "promotional", "offers", "updates", "digest"))
            is_terms = any(k in desc for k in ("terms", "agree", "accept", "policy", "privacy", "guidelines", "rules", "18"))
            if is_marketing:
                continue
            if is_terms or bool(f.get("required")):
                if terms_authorized:
                    fills.append({"selector": selector, "action": "check", "value": "true", "purpose": "accept_terms"})
                else:
                    requires_consent_approval = True
            continue

        # Support radio buttons (`<input type="radio">` and `[role="radio"]`)
        if ftype == "radio" or str(f.get("role") or "").lower() == "radio":
            if auth_screen == "LOGIN":
                continue
            r_group = str(f.get("name") or selector)
            if r_group in handled_radio_groups:
                continue
            r_pref = str(project_kit.get("account_type") or project_kit.get("role_choice") or "business").lower()
            if r_pref in desc or (bool(f.get("required")) and any(k in desc for k in ("business", "company", "organization", "personal", "individual"))):
                fills.append({"selector": selector, "action": "check", "value": "true", "purpose": "radio_choice"})
                handled_radio_groups.add(r_group)
            continue

        # Support accessible custom comboboxes (`[role="combobox"]`)
        if str(f.get("role") or "").lower() == "combobox" and tag != "select":
            if auth_screen == "LOGIN" or any(ig in desc for ig in IGNORED_SELECT_TOKENS):
                continue
            chosen = _match_select_option(f.get("options") or [], category, keywords, desc=desc)
            if chosen:
                pending_selects.append({"selector": selector, "action": "select_combobox", "value": chosen, "purpose": "combobox_field"})
            continue

        if tag == "select":
            if auth_screen == "LOGIN" or any(ig in desc for ig in IGNORED_SELECT_TOKENS):
                continue
            chosen = _match_select_option(f.get("options") or [], category, keywords, desc=desc)
            if chosen:
                pending_selects.append({"selector": selector, "action": "select", "value": chosen, "purpose": "select_field"})
            elif bool(f.get("required")):
                missing_required_fields.append(desc[:40] or selector)
            continue

        # Replay learned `field_hints` from `--teach` playbook for unfamiliar/custom field names
        learned_hints = (learned_playbook or {}).get("field_hints") or {}
        if learned_hints and ftype not in ("password", "hidden") and auth_screen != "LOGIN":
            hint_values = {
                "project_url": proj_url,
                "email": email,
                "username": username,
                "brand_name": brand,
                "short_bio": f"{short_bio} {proj_url}".strip()[:180] if (short_bio or proj_url) else "",
                "description": f"{long_desc}\nWebsite: {proj_url}".strip()[:580] if (long_desc or proj_url) else "",
                "title": (f"{brand} — {keywords[0]}" if keywords else brand)[:75] if brand else "",
            }
            lbl_raw = str(f.get("label") or f.get("aria_label") or "").strip()
            matched_hint_purpose = ""
            for h_purpose, h_sels in learned_hints.items():
                if not isinstance(h_sels, list) or not hint_values.get(h_purpose):
                    continue
                if selector in h_sels or (lbl_raw and f"label:{lbl_raw}" in h_sels):
                    matched_hint_purpose = h_purpose
                    break
            if matched_hint_purpose:
                val = hint_values[matched_hint_purpose]
                act_kind = "fill_rich" if tag == "contenteditable" else ("noop_already_filled" if cur_val == val else "fill")
                fills.append({"selector": selector, "action": act_kind, "value": val, "purpose": matched_hint_purpose})
                continue

        # 1. Password & Confirm-Password (`current-password`, `new-password`, `passconf`, `repassword`)
        if ftype == "password" or any(k in desc for k in ("password", "passwd", "passconf", "repass", "conf_pass", "pwd2")):
            if not password:
                return {
                    "mode": "NEEDS_USER_CREDENTIALS",
                    "auth_screen": auth_screen,
                    "fills": [],
                    "submit_selector": None,
                    "reason": "Authorized password is missing or masked; provide a valid password before continuing.",
                }
            if cur_val != password:
                fills.append({"selector": selector, "action": "fill", "value": password, "purpose": "password"})
            else:
                fills.append({"selector": selector, "action": "noop_already_filled", "value": password, "purpose": "password"})
            continue

        # 2. Email (exact `autocomplete="email"`, `type="email"`, or Email/Login label)
        if ftype == "email" or ac == "email" or any(k in desc for k in ("email", "e-mail")):
            if email:
                act = "noop_already_filled" if cur_val == email else "fill"
                fills.append({"selector": selector, "action": act, "value": email, "purpose": "email"})
            continue

        # Combined "Email or Username" input on login pages
        if any(k in desc for k in ("email or username", "username or email", "login_id", "identifier", "user_login")):
            val = email or username
            act = "noop_already_filled" if cur_val == val else "fill"
            fills.append({"selector": selector, "action": act, "value": val, "purpose": "email"})
            continue

        # In LOGIN mode, fill ONLY email/username + password + remember-skip (never fill DOB/Bio/URL on login screen!)
        if auth_screen == "LOGIN":
            if ac == "username" or "username" in desc:
                val = username if ("@" not in desc and email) else (email or username)
                fills.append({"selector": selector, "action": "fill", "value": val, "purpose": "username"})
            continue

        # 3. Date of Birth / Age (SIGNUP mode — only when explicitly provided in project_kit)
        dob_spec = _resolve_dob_or_age_field(f, desc, dob_group_seq, project_kit=project_kit)
        if dob_spec is not None:
            if dob_spec["purpose"].startswith("dob_part_"):
                dob_group_seq += 1
            if cur_val != dob_spec["value"]:
                fills.append({"selector": selector, **dob_spec})
            continue
        if any(k in desc for k in ("birth", "dob", "bday", "birthday", "date of birth")) or re.search(r"\b(?:age|your_age|user_age)\b", desc):
            if bool(f.get("required")):
                missing_required_fields.append(desc[:40] or selector)
            continue

        # 4. Website / Backlink URL
        if ftype == "url" or any(k in desc for k in ("website", "homepage", "site_url", "web_url", "your_url", "blog_url", "company_url", "link_url", "external_url", "portfolio", "url")):
            if proj_url:
                fills.append({"selector": selector, "action": "fill", "value": proj_url, "purpose": "project_url"})
            elif bool(f.get("required")):
                missing_required_fields.append("website_url")
            continue

        # 5. Username / Handle
        if ac == "username" or any(k in desc for k in ("username", "screen_name", "handle", "nick", "slug", "custom_url")):
            if username:
                fills.append({"selector": selector, "action": "fill", "value": username, "purpose": "username"})
            elif bool(f.get("required")):
                missing_required_fields.append("username")
            continue

        if "first_name" in desc or "firstname" in desc or "given-name" in desc:
            if first_name:
                fills.append({"selector": selector, "action": "fill", "value": first_name, "purpose": "first_name"})
            elif bool(f.get("required")):
                missing_required_fields.append("first_name")
            continue

        if "last_name" in desc or "lastname" in desc or "family-name" in desc:
            if last_name:
                fills.append({"selector": selector, "action": "fill", "value": last_name, "purpose": "last_name"})
            elif bool(f.get("required")):
                missing_required_fields.append("last_name")
            continue

        if ftype == "tel" or any(k in desc for k in ("phone", "mobile", "telephone")):
            if phone:
                fills.append({"selector": selector, "action": "fill", "value": phone, "purpose": "phone"})
            elif bool(f.get("required")):
                missing_required_fields.append("phone")
            continue

        if any(k in desc for k in ("street", "address")):
            if address:
                fills.append({"selector": selector, "action": "fill", "value": address, "purpose": "address"})
            elif bool(f.get("required")):
                missing_required_fields.append("address")
            continue

        if "city" in desc or "locality" in desc or "location" in desc:
            if city:
                fills.append({"selector": selector, "action": "fill", "value": city, "purpose": "city"})
            elif bool(f.get("required")):
                missing_required_fields.append("city")
            continue

        if "country" in desc:
            if country:
                fills.append({"selector": selector, "action": "fill", "value": country, "purpose": "country"})
            elif bool(f.get("required")):
                missing_required_fields.append("country")
            continue

        if any(k in desc for k in ("tag", "keyword", "topic")):
            if keywords:
                fills.append({"selector": selector, "action": "fill", "value": ", ".join(keywords[:5]), "purpose": "keywords"})
            continue

        if tag in ("textarea", "contenteditable") or any(k in desc for k in ("comment", "reply", "answer", "bio", "about", "description", "summary", "message", "body", "content", "pitch", "signature")):
            act_kind = "fill_rich" if tag == "contenteditable" else "fill"
            is_profile_or_bio = any(k in desc for k in ("bio", "about", "signature", "short", "tagline", "summary", "excerpt", "website"))
            if not is_profile_or_bio and (any(k in desc for k in ("comment", "reply", "answer")) or submission_type in ("Blog Commenting", "Question Answers (Q&A)")):
                val = generate_contextual_response(project_kit, page_title, page_h1, submission_type)
                fills.append({"selector": selector, "action": act_kind, "value": val, "purpose": "contextual_reply"})
            elif any(k in desc for k in ("short", "bio", "tagline", "summary", "excerpt", "signature")):
                if short_bio or proj_url:
                    fills.append({"selector": selector, "action": act_kind, "value": f"{short_bio} {proj_url}".strip()[:180], "purpose": "short_bio"})
                elif bool(f.get("required")):
                    missing_required_fields.append("short_bio")
            else:
                if long_desc or proj_url:
                    fills.append({"selector": selector, "action": act_kind, "value": f"{long_desc}\nWebsite: {proj_url}".strip()[:580], "purpose": "description"})
                elif bool(f.get("required")):
                    missing_required_fields.append("description")
            continue

        if any(k in desc for k in ("title", "headline", "subject", "listing_name")):
            if brand:
                headline = f"{brand} — {keywords[0]}" if keywords else brand
                fills.append({"selector": selector, "action": "fill", "value": headline[:75], "purpose": "title"})
            continue

        if any(k in desc for k in ("company", "business", "brand", "organization", "author", "full_name", "fullname", "your_name", "display_name", "name")):
            if brand:
                fills.append({"selector": selector, "action": "fill", "value": brand, "purpose": "brand_name"})
            elif bool(f.get("required")):
                missing_required_fields.append("brand_name")
            continue

    if requires_consent_approval:
        return {
            "mode": "NEEDS_USER_CONSENT",
            "auth_screen": auth_screen,
            "fills": [],
            "submit_selector": None,
            "reason": "Explicit user authorization required before accepting terms/consent agreements.",
        }

    if auth_screen == "SIGNUP" and missing_required_fields:
        return {
            "mode": "NEEDS_USER_REVIEW",
            "auth_screen": auth_screen,
            "fills": fills,
            "submit_selector": None,
            "missing_required_fields": missing_required_fields,
            "reason": f"Required signup fields lack explicit user-provided data: {', '.join(missing_required_fields[:4])}",
        }

    meaningful_purposes = {item["purpose"] for item in fills} - {"accept_terms"}
    if meaningful_purposes and pending_selects:
        fills.extend(pending_selects)

    if requires_manual_file and not meaningful_purposes:
        return {
            "mode": "NEEDS_USER_FILE",
            "auth_screen": auth_screen,
            "fills": [],
            "submit_selector": None,
            "reason": "Media upload required (configure an image/PDF file path or upload manually)",
        }

    if meaningful_purposes:
        submit_sel = _pick_form_submit_button(buttons, active_form_idx, auth_screen)
        form_fingerprint = "|".join(sorted(f["selector"] for f in fills))
        return {
            "mode": "FILL_AND_SUBMIT",
            "auth_screen": auth_screen,
            "fills": fills,
            "submit_selector": submit_sel,
            "form_fingerprint": form_fingerprint,
            "press_enter_fallback": submit_sel is None,
            "requires_manual_file": requires_manual_file,
        }

    # Replay learned manual navigation steps from --teach playbook when matching controls are visible
    for step in ((learned_playbook or {}).get("nav_steps") or []):
        if not isinstance(step, dict):
            continue
        st_sel = str(step.get("selector") or "").strip()
        st_lbl = str(step.get("label") or "").strip().lower()
        for el_kind, arr in (("button", buttons), ("link", links)):
            for el in arr:
                esel = str(el.get("selector") or "").strip()
                etxt = str(el.get("text") or "").strip()
                ehref = str(el.get("href") or "").strip()
                sig = f"teach:{esel or etxt[:40].lower()}"
                if sig in clicked_sigs:
                    continue
                if (st_sel and esel == st_sel) or (st_lbl and etxt and st_lbl == etxt.lower()):
                    return {
                        "mode": "CLICK_LINK" if el_kind == "link" else "CLICK_ELEMENT",
                        "auth_screen": auth_screen,
                        "fills": [],
                        "target": {"kind": el_kind, "selector": esel, "sig": sig, "label": etxt or st_lbl, "href": ehref},
                        "nav_selector": esel,
                        "nav_href": ehref,
                    }

    # Post-auth navigation: look for Edit Profile / Add Website / City selector / Skip onboarding
    if already_registered or auth_screen == "LOGGED_IN":
        if any(tok in (page_url or "").lower() for tok in ("selectcity", "choose-city", "select-location", "choose_city")):
            city_cta = _pick_city_or_region_link(links, project_kit, clicked_sigs)
            if city_cta:
                return {
                    "mode": "CLICK_LINK",
                    "auth_screen": auth_screen,
                    "fills": [],
                    "target": city_cta,
                    "nav_selector": city_cta["selector"],
                    "nav_href": city_cta["href"],
                }
        prof_cta = _pick_cta_element(buttons, links, PROFILE_BIO_NAV_CTAS, clicked_sigs)
        if prof_cta:
            return {
                "mode": "CLICK_ELEMENT",
                "auth_screen": auth_screen,
                "fills": [],
                "target": prof_cta,
                "nav_selector": prof_cta["selector"],
                "nav_href": prof_cta["href"],
            }
        skip_cta = _pick_cta_element(buttons, links, SURVEY_SKIP_CTAS, clicked_sigs)
        if skip_cta:
            return {
                "mode": "CLICK_ELEMENT",
                "auth_screen": auth_screen,
                "fills": [],
                "target": skip_cta,
                "nav_selector": skip_cta["selector"],
                "nav_href": skip_cta["href"],
            }

    _AUTH_ONLY_CTAS = {"create account", "sign up", "register", "sign in", "log in", "login", "join", "get started"}
    base_keywords = NAV_CTA_KEYWORDS_BY_TYPE.get(submission_type) or FALLBACK_AUTH_CTAS
    bp_keywords = tuple((backlink_strategy or {}).get("blueprint", {}).get("entry_route_keywords") or ())
    raw_keywords = bp_keywords + tuple(k for k in base_keywords if k not in bp_keywords) if bp_keywords else base_keywords
    if already_registered or auth_screen == "LOGGED_IN":
        target_keywords = tuple(k for k in raw_keywords if k not in _AUTH_ONLY_CTAS)
        fallback_keywords = tuple(k for k in FALLBACK_AUTH_CTAS if k not in _AUTH_ONLY_CTAS)
    else:
        target_keywords = raw_keywords
        fallback_keywords = FALLBACK_AUTH_CTAS
    cta = _pick_cta_element(buttons, links, target_keywords, clicked_sigs) if target_keywords else None
    if not cta and fallback_keywords and target_keywords is not fallback_keywords:
        cta = _pick_cta_element(buttons, links, fallback_keywords, clicked_sigs)
    if cta:
        return {
            "mode": "CLICK_LINK" if cta["kind"] == "link" else "CLICK_ELEMENT",
            "auth_screen": auth_screen,
            "fills": [],
            "target": cta,
            "nav_selector": cta["selector"],
            "nav_href": cta["href"],
        }

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key and (buttons or links):
        try:
            compact_btns = [{"sel": b["selector"], "txt": b["text"]} for b in buttons[:25] if b.get("text")]
            compact_lnks = [{"sel": l["selector"], "txt": l["text"], "href": l["href"]} for l in links[:30] if l.get("text")]
            prompt = (
                f"Goal: Complete {auth_screen} / '{submission_type}' backlink for {proj_url} on '{page_title}'. "
                f"Pick ONE selector to click next (never pick Google/Facebook/Apple OAuth, never pick file upload, never pick {list(clicked_sigs)[:10]}). "
                f"Buttons: {json.dumps(compact_btns)} Links: {json.dumps(compact_lnks)}. "
                f"Reply ONLY with JSON: {{\"selector\": \"...\", \"href\": \"...\"}} or {{\"selector\": \"\"}}"
            )
            resp = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=6.0,
            )
            if resp.status_code == 200:
                txt = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                s_idx, e_idx = txt.find("{"), txt.rfind("}")
                if s_idx != -1 and e_idx != -1:
                    parsed = json.loads(txt[s_idx : e_idx + 1])
                    chosen_sel = str(parsed.get("selector") or "").strip()
                    chosen_href = str(parsed.get("href") or "").strip()
                    if chosen_sel and f"llm:{chosen_sel}" not in clicked_sigs:
                        candidate_plan = {
                            "mode": "CLICK_ELEMENT",
                            "auth_screen": auth_screen,
                            "fills": [],
                            "target": {"kind": "button", "selector": chosen_sel, "sig": f"llm:{chosen_sel}", "label": "AI-selected CTA", "href": chosen_href},
                            "nav_selector": chosen_sel,
                            "nav_href": chosen_href,
                        }
                        if validate_planned_action(candidate_plan, page_url, allow_oauth=google_oauth_permitted)["valid"]:
                            return candidate_plan
        except Exception as exc:
            logger.debug(f"Gemini DOM selector fallback skipped: {exc}")

    return {"mode": "NO_ACTION", "auth_screen": auth_screen, "fills": []}


ALLOWED_PLANNER_MODES = {
    "FILL_AND_SUBMIT",
    "CLICK_ELEMENT",
    "CLICK_LINK",
    "NO_ACTION",
    "STOP_AUTH_STATE",
    "NEEDS_USER_CONSENT",
    "NEEDS_USER_REVIEW",
    "NEEDS_USER_CREDENTIALS",
    "NEEDS_USER_FILE",
}
ALLOWED_FILL_ACTIONS = {"fill", "fill_date", "fill_rich", "select", "select_combobox", "check", "upload", "noop_already_filled"}


def is_allowed_navigation_url(target_url: str, base_url_or_domain: str, allow_oauth: bool = False) -> bool:
    """Enforce domain allowlisting for navigation/redirect targets (blocks javascript:, data:, and stray third-party ad URLs)."""
    raw = str(target_url or "").strip()
    if not raw:
        return True
    low = raw.lower()
    if low.startswith(("javascript:", "data:", "vbscript:", "file:")):
        return False
    if raw.startswith(("/", "#", "?")):
        return True
    parsed_t = urlsplit(low)
    if parsed_t.scheme not in ("http", "https"):
        return False
    target_host = (parsed_t.hostname or "").removeprefix("www.")
    base_raw = str(base_url_or_domain or "").strip().lower()
    base_host = (urlsplit(base_raw).hostname if "://" in base_raw else base_raw.split("/")[0]).removeprefix("www.")
    if not target_host or not base_host:
        return False
    if target_host == base_host or target_host.endswith("." + base_host) or base_host.endswith("." + target_host):
        return True
    if allow_oauth:
        for sso in EXTERNAL_SSO_LOGIN_HOSTS:
            sso_host = sso.split("/", 1)[0]
            if target_host == sso_host or target_host.endswith("." + sso_host):
                return True
    return False


def validate_planned_action(
    plan: Dict[str, Any],
    base_url_or_domain: str,
    allow_oauth: bool = False,
) -> Dict[str, Any]:
    """Validate planner output against an action allowlist, safe selector syntax, and domain boundaries."""
    mode = str(plan.get("mode") or "")
    if mode not in ALLOWED_PLANNER_MODES:
        return {"valid": False, "reason": f"Disallowed planner mode: {mode}"}
    for item in (plan.get("fills") or []):
        act = str(item.get("action") or "")
        sel = str(item.get("selector") or "").strip()
        if act not in ALLOWED_FILL_ACTIONS or not sel:
            return {"valid": False, "reason": f"Disallowed fill action or empty selector: {act}"}
    if mode in ("CLICK_ELEMENT", "CLICK_LINK"):
        nav_href = str(plan.get("nav_href") or "").strip()
        if nav_href and not is_allowed_navigation_url(nav_href, base_url_or_domain, allow_oauth=allow_oauth):
            return {"valid": False, "reason": f"Navigation URL outside allowed domain: {nav_href[:60]}"}
        nav_sel = str(plan.get("nav_selector") or "").strip()
        if not nav_sel and not nav_href:
            return {"valid": False, "reason": "Click action missing both selector and href"}
        if any(bad in nav_sel.lower() for bad in ("javascript:", "<script", "eval(")):
            return {"valid": False, "reason": "Unsafe selector pattern"}
    return {"valid": True, "reason": ""}
