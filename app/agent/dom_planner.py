"""
LinkPilot AI — Safe DOM Form Planner & Human-Verification Gate Detector.
app/agent/dom_planner.py

Responsibilities:
  1. Detect CAPTCHAs, Cloudflare Turnstile, anti-bot challenges, and 2FA/OTP prompts
     so the browser agent NEVER attempts to solve or bypass them — instead pausing
     immediately (`NEEDS_USER_ACTION`) for the human user in visible Chrome.
  2. Map extracted live DOM form controls (`input`, `textarea`, `select`, `button`, `a`)
     to the user's Project Kit according to the 18-category submission playbook,
     with optional Gemini API enhancement when `GEMINI_API_KEY` is configured.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import httpx
from loguru import logger

HUMAN_GATE_HTML_MARKERS: tuple[tuple[str, str], ...] = (
    ("cf-turnstile", "Cloudflare Turnstile human verification detected"),
    ("challenges.cloudflare.com", "Cloudflare anti-bot challenge detected"),
    ("cf-browser-verification", "Cloudflare browser verification gate detected"),
    ("g-recaptcha", "Google reCAPTCHA widget detected"),
    ("recaptcha/api", "Google reCAPTCHA challenge detected"),
    ("h-captcha", "hCaptcha widget detected"),
    ("hcaptcha.com/1/api.js", "hCaptcha challenge detected"),
    ("altcha-widget", "Altcha proof-of-work challenge detected"),
    ("arkoselabs.com", "Arkose FunCaptcha challenge detected"),
)

HUMAN_GATE_TITLE_MARKERS: tuple[tuple[str, str], ...] = (
    ("just a moment", "Cloudflare anti-bot interstitial active"),
    ("attention required", "Cloudflare security block / verification page"),
    ("verify you are human", "Human verification gate active"),
    ("security check", "Website security check requires manual action"),
    ("access denied", "Access denied / bot-firewall page"),
)

OTP_AND_OAUTH_MARKERS: tuple[str, ...] = (
    "enter verification code",
    "one-time password",
    "enter the 6-digit code",
    "two-factor authentication",
    "confirm your email to continue",
    "check your inbox to verify",
)

NAV_CTA_KEYWORDS_BY_TYPE: Dict[str, tuple[str, ...]] = {
    "Guest Posting": ("write for us", "guest post", "contribute", "submit article", "become a contributor"),
    "Article Submission": ("submit article", "publish article", "write", "new story", "register", "sign up"),
    "Directory Submission": ("submit site", "submit url", "add url", "add site", "suggest site", "submit link"),
    "Business Listing": ("add business", "add listing", "claim listing", "list your business", "register", "sign up"),
    "Classifieds": ("post ad", "post free ad", "place ad", "publish ad", "free classifieds"),
    "Forum Participation": ("register", "sign up", "create account", "join"),
    "Question Answers (Q&A)": ("ask question", "sign up", "register", "join"),
    "Social Bookmarking": ("submit link", "add bookmark", "sign up", "register"),
    "Profile Creation": ("sign up", "register", "create account", "join", "get started"),
    "Web 2.0 Blogs": ("start a blog", "create blog", "get started", "sign up", "register", "write"),
    "Image Submission": ("upload", "upload image", "submit image", "sign up"),
    "Infographic Submission": ("submit infographic", "upload", "sign up"),
    "PDF / Doc Submission": ("upload", "upload document", "submit", "sign up"),
    "Video Submission": ("upload", "sign up", "join", "register"),
    "Digital PR / HARO": ("submit press release", "register", "sign up", "pitch"),
}

PROFILE_SETTINGS_KEYWORDS: tuple[str, ...] = (
    "edit profile",
    "profile settings",
    "account settings",
    "my profile",
    "customize profile",
)


def detect_human_verification_gate(
    html_text: str,
    page_url: str = "",
    page_title: str = "",
) -> Dict[str, Any]:
    """
    Inspect page HTML and title for CAPTCHAs, anti-bot challenges, or email OTP gates.
    When detected, automation MUST stop on this page and hand control to the user.
    """
    title_low = (page_title or "").lower()
    html_low = (html_text or "")[:250_000].lower()

    for tok, msg in HUMAN_GATE_TITLE_MARKERS:
        if tok in title_low:
            return {"gated": True, "gate_type": "ANTI_BOT", "reason": msg}

    for tok, msg in HUMAN_GATE_HTML_MARKERS:
        if tok in html_low:
            return {"gated": True, "gate_type": "CAPTCHA", "reason": msg}

    for otp_tok in OTP_AND_OAUTH_MARKERS:
        if otp_tok in html_low:
            return {
                "gated": True,
                "gate_type": "OTP_OR_EMAIL_VERIFY",
                "reason": f"Manual verification required ('{otp_tok}')",
            }

    return {"gated": False, "gate_type": None, "reason": ""}


def generate_contextual_response(
    project_kit: Dict[str, Any],
    page_title: str,
    page_h1: str,
    submission_type: str,
) -> str:
    """
    Generate a genuine, relevant comment / answer / pitch tailored to the page topic.
    Uses Gemini REST API when GEMINI_API_KEY is present; otherwise uses clean deterministic synthesis.
    """
    topic = (page_h1 or page_title or "this topic").strip()[:110]
    brand = project_kit.get("brand_name") or "our team"
    proj_url = project_kit.get("project_url") or ""
    short_bio = project_kit.get("short_bio") or ""

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            prompt = (
                f"Write a concise, genuine, non-spammy 2-3 sentence {submission_type} contribution "
                f"about '{topic}'. Add practical value to the discussion. "
                f"Context about author: {brand} ({short_bio}). Do NOT use hashtags or salesy hype."
            )
            resp = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=6.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                candidates = data.get("candidates") or []
                if candidates:
                    parts = ((candidates[0].get("content") or {}).get("parts") or [])
                    if parts and parts[0].get("text"):
                        return str(parts[0]["text"]).strip()[:600]
        except Exception as exc:
            logger.debug(f"Gemini contextual response fallback: {exc}")

    if submission_type == "Guest Posting":
        return (
            f"Hi Editorial Team, really enjoyed your coverage on '{topic}'. "
            f"I lead content at {brand} ({proj_url}) and would love to contribute an original, "
            f"data-backed guide for your readers. {short_bio}"
        )[:550]

    return (
        f"Thanks for sharing these practical insights on {topic}. "
        f"Focusing on consistent fundamentals and real user experience makes a measurable difference here — "
        f"appreciate the clear breakdown."
    )[:450]


def _field_descriptor(field: Dict[str, Any]) -> str:
    parts = [
        str(field.get("name") or ""),
        str(field.get("id") or ""),
        str(field.get("placeholder") or ""),
        str(field.get("label") or ""),
        str(field.get("aria_label") or ""),
    ]
    return " ".join(parts).lower()


def _match_select_option(options: List[Dict[str, str]], target_text: str, keywords: List[str]) -> Optional[str]:
    if not options:
        return None
    probes = [target_text.lower()] + [k.lower() for k in keywords if k]
    for opt in options:
        val = str(opt.get("value") or "").strip()
        lbl = str(opt.get("text") or "").strip().lower()
        if not val or lbl in ("select", "choose", "--", "select category", "choose category"):
            continue
        if any(p and (p in lbl or lbl in p) for p in probes):
            return val
    # Fallback to first valid non-placeholder option
    for opt in options:
        val = str(opt.get("value") or "").strip()
        lbl = str(opt.get("text") or "").strip().lower()
        if val and not any(tok in lbl for tok in ("select", "choose", "none", "--")):
            return val
    return None


def plan_form_actions(
    dom_snapshot: Dict[str, Any],
    project_kit: Dict[str, Any],
    submission_type: str,
    already_registered: bool = False,
) -> Dict[str, Any]:
    """
    Given a live DOM snapshot (`fields`, `buttons`, `links`, `page_title`, `h1`),
    return an ordered execution plan:
      - `mode`: 'FILL_AND_SUBMIT' | 'CLICK_LINK' | 'NEEDS_USER_FILE' | 'NO_ACTION'
      - `fills`: list of {selector, action: 'fill'|'select'|'check', value, field_purpose}
      - `submit_selector`: button/input selector to submit form
      - `nav_selector` / `nav_href`: link to click when navigating to signup/submit form
    """
    fields: List[Dict[str, Any]] = dom_snapshot.get("fields") or []
    buttons: List[Dict[str, Any]] = dom_snapshot.get("buttons") or []
    links: List[Dict[str, Any]] = dom_snapshot.get("links") or []
    page_title = str(dom_snapshot.get("page_title") or "")
    page_h1 = str(dom_snapshot.get("h1") or "")

    fills: List[Dict[str, Any]] = []
    requires_manual_file = False

    brand = str(project_kit.get("brand_name") or "Brand")
    proj_url = str(project_kit.get("project_url") or "")
    email = str(project_kit.get("contact_email") or "")
    username = str(project_kit.get("username") or "brand_official")
    password = str(project_kit.get("signup_password") or "LinkPilot!2026")
    short_bio = str(project_kit.get("short_bio") or "")
    long_desc = str(project_kit.get("long_description") or short_bio)
    category = str(project_kit.get("category") or "Business")
    keywords = list(project_kit.get("anchor_keywords") or [])
    phone = str(project_kit.get("phone") or "")
    address = str(project_kit.get("address") or "")
    city = str(project_kit.get("city") or "")
    country = str(project_kit.get("country") or "")

    for f in fields:
        selector = str(f.get("selector") or "").strip()
        if not selector:
            continue
        tag = str(f.get("tag") or "input").lower()
        ftype = str(f.get("type") or "text").lower()
        desc = _field_descriptor(f)

        # NEVER touch anything resembling a CAPTCHA, honeypot, or anti-bot input
        if any(bad in desc for bad in ("captcha", "turnstile", "honeypot", "hp_", "bot_check", "g-recaptcha", "h-captcha")):
            continue
        if ftype in ("hidden", "submit", "button", "reset", "image"):
            continue

        if ftype == "file":
            local_asset = str(project_kit.get("asset_file_path") or "").strip()
            if local_asset and os.path.exists(local_asset):
                fills.append({"selector": selector, "action": "upload", "value": local_asset, "purpose": "file_upload"})
            else:
                requires_manual_file = True
            continue

        if ftype == "checkbox":
            if any(k in desc for k in ("terms", "agree", "accept", "policy", "privacy", "guidelines", "rules")):
                fills.append({"selector": selector, "action": "check", "value": "true", "purpose": "accept_terms"})
            continue

        if tag == "select":
            chosen = _match_select_option(f.get("options") or [], category, keywords)
            if chosen:
                fills.append({"selector": selector, "action": "select", "value": chosen, "purpose": "category"})
            continue

        if ftype == "password" or "password" in desc or "passwd" in desc:
            fills.append({"selector": selector, "action": "fill", "value": password, "purpose": "password"})
            continue

        if ftype == "email" or "email" in desc or "e-mail" in desc:
            if email:
                fills.append({"selector": selector, "action": "fill", "value": email, "purpose": "email"})
            continue

        if ftype == "url" or any(k in desc for k in ("website", "homepage", "site_url", "web_url", "your_url", "blog_url", "company_url", "link_url", "url")):
            if "search" not in desc and proj_url:
                fills.append({"selector": selector, "action": "fill", "value": proj_url, "purpose": "project_url"})
            continue

        if any(k in desc for k in ("username", "user_login", "screen_name", "handle", "nick")):
            fills.append({"selector": selector, "action": "fill", "value": username, "purpose": "username"})
            continue

        if ftype == "tel" or any(k in desc for k in ("phone", "mobile", "telephone")):
            if phone:
                fills.append({"selector": selector, "action": "fill", "value": phone, "purpose": "phone"})
            continue

        if any(k in desc for k in ("street", "address")):
            if address:
                fills.append({"selector": selector, "action": "fill", "value": address, "purpose": "address"})
            continue

        if "city" in desc or "locality" in desc:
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

        if tag == "textarea" or any(k in desc for k in ("comment", "reply", "answer", "bio", "about", "description", "summary", "message", "body", "content", "pitch")):
            if any(k in desc for k in ("comment", "reply", "answer")) or submission_type in ("Blog Commenting", "Forum Participation", "Question Answers (Q&A)"):
                val = generate_contextual_response(project_kit, page_title, page_h1, submission_type)
                fills.append({"selector": selector, "action": "fill", "value": val, "purpose": "contextual_reply"})
            elif any(k in desc for k in ("short", "bio", "tagline", "summary", "excerpt")):
                fills.append({"selector": selector, "action": "fill", "value": short_bio, "purpose": "short_bio"})
            else:
                fills.append({"selector": selector, "action": "fill", "value": long_desc, "purpose": "description"})
            continue

        if any(k in desc for k in ("title", "headline", "subject", "listing_name")):
            headline = f"{brand} — {keywords[0]}" if keywords else brand
            fills.append({"selector": selector, "action": "fill", "value": headline[:75], "purpose": "title"})
            continue

        if any(k in desc for k in ("company", "business", "brand", "organization", "author", "full_name", "fullname", "your_name", "name")):
            if "search" not in desc:
                fills.append({"selector": selector, "action": "fill", "value": brand, "purpose": "brand_name"})
            continue

    if requires_manual_file and not fills:
        return {
            "mode": "NEEDS_USER_FILE",
            "fills": [],
            "submit_selector": None,
            "reason": "File upload input detected — select your image/PDF file in the open Chrome window",
        }

    # Find matching submit button when we have meaningful form fields to fill
    meaningful_purposes = {item["purpose"] for item in fills} - {"accept_terms"}
    if meaningful_purposes:
        submit_sel = None
        preferred_btn_words = (
            "submit", "register", "sign up", "create account", "post", "publish",
            "save", "continue", "add listing", "add url", "join", "send",
        )
        for b in buttons:
            btxt = str(b.get("text") or "").lower().strip()
            bsel = str(b.get("selector") or "").strip()
            if not bsel or any(skip in btxt for skip in ("cancel", "reset", "search", "delete", "logout", "log out")):
                continue
            if any(w in btxt for w in preferred_btn_words) or str(b.get("type") or "").lower() == "submit":
                submit_sel = bsel
                break
        return {
            "mode": "FILL_AND_SUBMIT",
            "fills": fills,
            "submit_selector": submit_sel,
            "requires_manual_file": requires_manual_file,
        }

    # Otherwise look for navigation link to reach Signup / Submit / Profile Settings page
    target_keywords = PROFILE_SETTINGS_KEYWORDS if already_registered else (
        NAV_CTA_KEYWORDS_BY_TYPE.get(submission_type)
        or ("submit", "sign up", "register", "create account", "add listing", "write for us")
    )
    for lnk in links:
        ltxt = (str(lnk.get("text") or "") + " " + str(lnk.get("href") or "")).lower()
        lsel = str(lnk.get("selector") or "").strip()
        lhref = str(lnk.get("href") or "").strip()
        if any(kw in ltxt for kw in target_keywords):
            return {
                "mode": "CLICK_LINK",
                "fills": [],
                "nav_selector": lsel,
                "nav_href": lhref,
            }

    return {"mode": "NO_ACTION", "fills": []}
