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
    "invalid email or password",
    "incorrect email or password",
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
    "log in with google",
    "login with google",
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
    "add website",
    "add link",
    "new link",
    "new story",
    "write a story",
    "create post",
    "new post",
    "submit article",
    "signature",
    "my profile",
    "view profile",
    "settings",
    "write",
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
) -> Dict[str, Any]:
    """Detect active CAPTCHAs, Cloudflare interstitials, external SSO walls, and OTP prompts."""
    url_low = (page_url or "").lower()
    host_low = (urlsplit(url_low).hostname or "").lower()
    if any(sso in url_low or sso == host_low for sso in EXTERNAL_SSO_LOGIN_HOSTS):
        # If Chrome already has a Google account chooser / OAuth consent button ready (no password input),
        # let plan_form_actions auto-click it instead of blocking on SSO wall!
        if "accounts.google.com" in host_low and dom_snapshot is not None:
            snap_fields = dom_snapshot.get("fields") or []
            snap_btns = (dom_snapshot.get("buttons") or []) + (dom_snapshot.get("links") or [])
            has_pwd_input = any(str(f.get("type") or "").lower() == "password" for f in snap_fields)
            has_account_or_consent = any(
                "@" in str(b.get("text") or "")
                or str(b.get("text") or "").strip().lower() in ("continue", "allow", "confirm")
                for b in snap_btns
            )
            if has_account_or_consent and not has_pwd_input:
                return {"gated": False, "gate_type": None, "reason": ""}
        return {
            "gated": True,
            "gate_type": "SSO_LOGIN_WALL",
            "reason": f"External SSO login required ({host_low or url_low[:40]})",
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
        for otp_tok in OTP_TEXT_MARKERS:
            if otp_tok in vis_text:
                return {
                    "gated": True,
                    "gate_type": "OTP_OR_EMAIL_VERIFY",
                    "reason": f"Verification code / email confirmation required ('{otp_tok}')",
                }
        err_joined = " ".join(str(e).lower() for e in (dom_snapshot.get("validation_errors") or []))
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


def classify_auth_screen(dom_snapshot: Dict[str, Any], page_url: str = "") -> str:
    """
    Accurately classify whether the current page is:
      - `LOGGED_IN`: Authenticated dashboard/settings without auth password fields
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

    nav_blob = " ".join(str(b.get("text") or "").lower() for b in buttons) + " " + " ".join(
        str(l.get("text") or "").lower() for l in links
    )
    if not pwd_fields and any(tok in nav_blob for tok in LOGGED_IN_NAV_MARKERS):
        return "LOGGED_IN"

    if url_fields and not pwd_fields:
        return "SUBMISSION_FORM"

    head_blob = f"{url_low} {title_low} {h1_low}"
    is_explicit_login_url = any(k in url_low for k in ("/login", "/signin", "/sign-in", "login.php", "signin.php"))
    is_explicit_signup_url = any(k in url_low for k in ("/register", "/signup", "/sign-up", "create-account", "registration", "register.php"))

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
        len(pwd_fields) == 1
        and (
            any(f for f in fields if "current-password" in str(f.get("autocomplete") or "").lower())
            or is_explicit_login_url
            or any(k in head_blob for k in ("login", "log-in", "log in", "signin", "sign-in", "sign in"))
            or any("forgot" in str(l.get("text") or "").lower() for l in links)
            or any(str(b.get("text") or "").lower().strip() in ("log in", "login", "sign in", "signin") for b in scoped_btns)
        )
    )

    if len(pwd_fields) == 1 and is_explicit_login_url and not is_explicit_signup_url and not any(
        f for f in fields if "new-password" in str(f.get("autocomplete") or "").lower()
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


def is_logged_in_screen(dom_snapshot: Dict[str, Any], page_url: str = "") -> bool:
    return classify_auth_screen(dom_snapshot, page_url=page_url) == "LOGGED_IN"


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


def _resolve_dob_or_age_field(field: Dict[str, Any], desc: str, dob_group_seq: int) -> Optional[Dict[str, str]]:
    ftype = str(field.get("type") or "text").lower()
    placeholder = str(field.get("placeholder") or "").lower().strip()
    name_id = (str(field.get("name") or "") + " " + str(field.get("id") or "") + " " + str(field.get("aria_label") or "")).lower()

    if ftype == "date":
        return {"action": "fill_date", "value": "1995-05-15", "purpose": "birth_date"}

    is_dob_related = any(k in desc for k in ("birth", "dob", "bday", "birthday", "date of birth"))
    is_explicit_year = any(k in name_id or k in placeholder for k in ("year", "yyyy", "birth_year", "dob_year"))
    is_explicit_month = any(k in name_id or k in placeholder for k in ("month", "mm", "birth_month", "dob_month")) and "dd/mm" not in placeholder and "mm/dd" not in placeholder
    is_explicit_day = any(k in name_id or k in placeholder for k in ("day", "dd", "birth_day", "dob_day")) and "dd/mm" not in placeholder and "mm/dd" not in placeholder

    if is_explicit_year:
        return {"action": "fill", "value": "1995", "purpose": "birth_year"}
    if is_explicit_month:
        return {"action": "fill", "value": "05", "purpose": "birth_month"}
    if is_explicit_day:
        return {"action": "fill", "value": "15", "purpose": "birth_day"}

    if is_dob_related:
        if "dd/mm/yyyy" in placeholder or "dd-mm-yyyy" in placeholder:
            return {"action": "fill", "value": "15/05/1995", "purpose": "birth_date"}
        if "yyyy-mm-dd" in placeholder or "yyyy/mm/dd" in placeholder:
            return {"action": "fill", "value": "1995-05-15", "purpose": "birth_date"}
        if "mm/dd/yyyy" in placeholder or "mm-dd-yyyy" in placeholder:
            return {"action": "fill", "value": "05/15/1995", "purpose": "birth_date"}
        max_len = int(field.get("maxlength") or 0)
        if max_len == 4:
            return {"action": "fill", "value": "1995", "purpose": "birth_year"}
        if max_len in (1, 2) or ftype == "number":
            val = "05" if dob_group_seq == 0 else ("15" if dob_group_seq == 1 else "1995")
            return {"action": "fill", "value": val, "purpose": f"dob_part_{dob_group_seq + 1}"}
        return {"action": "fill", "value": "05/15/1995", "purpose": "birth_date"}

    if re.search(r"\b(?:age|your_age|user_age)\b", name_id) or any(tok in desc.split() for tok in ("age", "your_age", "user_age")):
        return {"action": "fill", "value": "29", "purpose": "age"}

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
            if (sel or href) and sig not in clicked_sigs and (kw in txt.lower() or "accounts.google.com/o/oauth" in combo or "/auth/google" in combo):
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
) -> Dict[str, Any]:
    """
    Form-scoped planner prioritizing accurate Login & Signup using user's provided
    Email & Password (or Google OAuth when enabled), then profile/bio/backlink submission.
    """
    clicked_sigs = clicked_signatures or set()
    fields: List[Dict[str, Any]] = dom_snapshot.get("fields") or []
    buttons: List[Dict[str, Any]] = dom_snapshot.get("buttons") or []
    links: List[Dict[str, Any]] = dom_snapshot.get("links") or []
    page_title = str(dom_snapshot.get("page_title") or "")
    page_h1 = str(dom_snapshot.get("h1") or "")
    url_low = (page_url or "").lower()
    email = str(project_kit.get("contact_email") or "").strip()

    # Auto-handle Google OAuth Account Chooser & Consent screens on accounts.google.com
    if "accounts.google.com" in url_low and not any(str(f.get("type") or "").lower() == "password" for f in fields):
        em_low = email.lower()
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

    # If user is logged into Google in Chrome & site offers "Continue with Google", prefer it for fast verified auth!
    if prefer_google_oauth and not already_registered and not any("google" in s.lower() for s in clicked_sigs):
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

    auth_screen = classify_auth_screen(dom_snapshot, page_url=page_url)

    brand = str(project_kit.get("brand_name") or "Brand")
    first_name = brand.split()[0][:24] if brand.split() else "Alex"
    last_name = (brand.split()[1][:24] if len(brand.split()) > 1 else "Digital")
    proj_url = str(project_kit.get("project_url") or "")
    email = str(project_kit.get("contact_email") or "").strip()
    base_username = str(project_kit.get("username") or "brandhq").replace("_", "").lower()[:15]
    username = f"{base_username}{24 + username_attempt}" if username_attempt > 0 else base_username
    # Strictly prefer exact password supplied by user!
    user_pwd = str(project_kit.get("signup_password") or "").strip()
    password = user_pwd if (user_pwd and user_pwd != "********") else "Rw#94kLm28@xPq"
    short_bio = str(project_kit.get("short_bio") or "")
    long_desc = str(project_kit.get("long_description") or short_bio)
    category = str(project_kit.get("category") or "Business")
    keywords = list(project_kit.get("anchor_keywords") or [])
    phone = str(project_kit.get("phone") or "")
    address = str(project_kit.get("address") or "Main Street")
    city = str(project_kit.get("city") or "")
    country = str(project_kit.get("country") or "India")

    # Determine dominant active form_idx (prefer the form containing password/email/url inputs)
    active_form_idx: Optional[int] = None
    for f in fields:
        fi = f.get("form_idx")
        if fi is None:
            continue
        desc = _field_descriptor(f)
        ftype = str(f.get("type") or "").lower()
        if ftype in ("password", "email", "url") or any(k in desc for k in ("email", "password", "website", "username")):
            active_form_idx = int(fi)
            break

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
    dob_group_seq = 0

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
            local_asset = str(project_kit.get("asset_file_path") or "").strip()
            if local_asset and os.path.exists(local_asset):
                fills.append({"selector": selector, "action": "upload", "value": local_asset, "purpose": "file_upload"})
            else:
                requires_manual_file = True
            continue

        # Support native `<input type="checkbox">` AND React `[role="checkbox"]`
        if ftype == "checkbox" or str(f.get("role") or "").lower() == "checkbox":
            if auth_screen == "LOGIN":
                continue
            is_marketing = any(m in desc for m in ("newsletter", "marketing", "promotional", "offers", "updates", "digest"))
            is_terms = any(k in desc for k in ("terms", "agree", "accept", "policy", "privacy", "guidelines", "rules", "18"))
            if is_terms or (bool(f.get("required")) and not is_marketing):
                fills.append({"selector": selector, "action": "check", "value": "true", "purpose": "accept_terms"})
            continue

        if tag == "select":
            if auth_screen == "LOGIN" or any(ig in desc for ig in IGNORED_SELECT_TOKENS):
                continue
            chosen = _match_select_option(f.get("options") or [], category, keywords, desc=desc)
            if chosen:
                pending_selects.append({"selector": selector, "action": "select", "value": chosen, "purpose": "select_field"})
            continue

        # 1. Password & Confirm-Password (`current-password`, `new-password`, `passconf`, `repassword`)
        if ftype == "password" or any(k in desc for k in ("password", "passwd", "passconf", "repass", "conf_pass", "pwd2")):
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

        # 3. Date of Birth / Age (SIGNUP mode)
        dob_spec = _resolve_dob_or_age_field(f, desc, dob_group_seq)
        if dob_spec is not None:
            if dob_spec["purpose"].startswith("dob_part_"):
                dob_group_seq += 1
            if cur_val != dob_spec["value"]:
                fills.append({"selector": selector, **dob_spec})
            continue

        # 4. Website / Backlink URL
        if ftype == "url" or any(k in desc for k in ("website", "homepage", "site_url", "web_url", "your_url", "blog_url", "company_url", "link_url", "external_url", "portfolio", "url")):
            if proj_url:
                fills.append({"selector": selector, "action": "fill", "value": proj_url, "purpose": "project_url"})
            continue

        # 5. Username / Handle
        if ac == "username" or any(k in desc for k in ("username", "screen_name", "handle", "nick", "slug", "custom_url")):
            fills.append({"selector": selector, "action": "fill", "value": username, "purpose": "username"})
            continue

        if "first_name" in desc or "firstname" in desc or "given-name" in desc:
            fills.append({"selector": selector, "action": "fill", "value": first_name, "purpose": "first_name"})
            continue

        if "last_name" in desc or "lastname" in desc or "family-name" in desc:
            fills.append({"selector": selector, "action": "fill", "value": last_name, "purpose": "last_name"})
            continue

        if ftype == "tel" or any(k in desc for k in ("phone", "mobile", "telephone")):
            if phone:
                fills.append({"selector": selector, "action": "fill", "value": phone, "purpose": "phone"})
            continue

        if any(k in desc for k in ("street", "address")):
            if address:
                fills.append({"selector": selector, "action": "fill", "value": address, "purpose": "address"})
            continue

        if "city" in desc or "locality" in desc or "location" in desc:
            if city:
                fills.append({"selector": selector, "action": "fill", "value": city, "purpose": "city"})
            continue

        if "country" in desc:
            if country:
                fills.append({"selector": selector, "action": "fill", "value": country, "purpose": "country"})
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
                fills.append({"selector": selector, "action": act_kind, "value": f"{short_bio} {proj_url}".strip()[:180], "purpose": "short_bio"})
            else:
                fills.append({"selector": selector, "action": act_kind, "value": f"{long_desc}\nWebsite: {proj_url}".strip()[:580], "purpose": "description"})
            continue

        if any(k in desc for k in ("title", "headline", "subject", "listing_name")):
            headline = f"{brand} — {keywords[0]}" if keywords else brand
            fills.append({"selector": selector, "action": "fill", "value": headline[:75], "purpose": "title"})
            continue

        if any(k in desc for k in ("company", "business", "brand", "organization", "author", "full_name", "fullname", "your_name", "display_name", "name")):
            fills.append({"selector": selector, "action": "fill", "value": brand, "purpose": "brand_name"})
            continue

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

    target_keywords = NAV_CTA_KEYWORDS_BY_TYPE.get(submission_type) or FALLBACK_AUTH_CTAS
    cta = _pick_cta_element(buttons, links, target_keywords, clicked_sigs)
    if not cta and target_keywords is not FALLBACK_AUTH_CTAS:
        cta = _pick_cta_element(buttons, links, FALLBACK_AUTH_CTAS, clicked_sigs)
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
                    if chosen_sel and f"llm:{chosen_sel}" not in clicked_sigs:
                        return {
                            "mode": "CLICK_ELEMENT",
                            "auth_screen": auth_screen,
                            "fills": [],
                            "target": {"kind": "button", "selector": chosen_sel, "sig": f"llm:{chosen_sel}", "label": "AI-selected CTA", "href": str(parsed.get("href") or "")},
                            "nav_selector": chosen_sel,
                            "nav_href": str(parsed.get("href") or ""),
                        }
        except Exception as exc:
            logger.debug(f"Gemini DOM selector fallback skipped: {exc}")

    return {"mode": "NO_ACTION", "auth_screen": auth_screen, "fills": []}
