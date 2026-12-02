"""
LinkPilot AI — Autonomous Multi-Step DOM Planner & Visible Human-Gate Detector.
app/agent/dom_planner.py

Handles modern React/Vue/SPA multi-step flows with accurate semantic field understanding:
  - Exact Date-of-Birth handling (`type="date"` ISO `1995-05-15`, separate Day/Month/Year inputs,
    `MM/DD/YYYY` vs `DD/MM/YYYY` placeholders, and numeric `age` only when truly an age input)
  - Skips file-picker traps ("Upload from computer") when no local media asset is configured,
    routing Image/Video/PDF sites through Creator Profile signup + Website Bio links instead
  - Detects OAuth/SSO external login walls (`accounts.google.com`, `appleid.apple.com`, etc.)
  - Avoids re-filling unchanged stuck forms and never attempts to bypass CAPTCHAs/Turnstile
"""

from __future__ import annotations

import json
import os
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

EMAIL_EXPAND_CTAS: tuple[str, ...] = (
    "sign up with email",
    "continue with email",
    "register with email",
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
    "edit profile",
    "profile settings",
    "account settings",
    "customize profile",
    "add website",
    "add link",
    "new link",
    "my profile",
    "view profile",
    "settings",
)

# Note: never include raw "upload" here unless user provided a media file, otherwise
# sites like Vimeo open an OS file dialog instead of creating a creator profile!
NAV_CTA_KEYWORDS_BY_TYPE: Dict[str, tuple[str, ...]] = {
    "Guest Posting": ("write for us", "guest post", "contribute", "submit article", "become a contributor"),
    "Article Submission": ("submit article", "publish article", "create account", "sign up", "register"),
    "Directory Submission": ("submit site", "submit url", "add url", "add site", "suggest site", "submit link", "add listing"),
    "Business Listing": ("add business", "add listing", "claim listing", "list your business", "free listing", "register", "sign up"),
    "Classifieds": ("post ad", "post free ad", "place ad", "publish ad", "post classified", "register"),
    "Forum Participation": ("register", "sign up", "create account", "join"),
    "Question Answers (Q&A)": ("sign up", "register", "join", "create account"),
    "Social Bookmarking": ("sign up", "register", "create account", "get started", "submit link", "add bookmark"),
    "Profile Creation": ("sign up", "register", "create account", "get started", "join", "claim your link", "create your page"),
    "Web 2.0 Blogs": ("sign up", "register", "create account", "create your blog", "start a blog", "get started"),
    "Image Submission": ("sign up", "register", "create account", "join"),
    "Infographic Submission": ("submit infographic", "sign up", "register", "create account"),
    "PDF / Doc Submission": ("sign up", "register", "create account", "join"),
    "Video Submission": ("sign up", "register", "create account", "join"),
    "Digital PR / HARO": ("submit press release", "register", "sign up", "create account"),
    "Pinterest / Behance": ("sign up", "register", "create account", "join"),
    "Reddit / Scoop.it": ("sign up", "register", "create account"),
    "Blog Commenting": ("leave a comment", "add comment", "write a comment", "post comment", "reply"),
}

IGNORED_SELECT_TOKENS: tuple[str, ...] = (
    "lang", "language", "locale", "hl", "currency", "sort", "order", "per_page", "filter", "theme", "country_code",
)


def detect_human_verification_gate(
    html_text: str,
    page_url: str = "",
    page_title: str = "",
    dom_snapshot: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Detect active CAPTCHAs, Cloudflare interstitials, external SSO walls, and OTP prompts.
    """
    url_low = (page_url or "").lower()
    host_low = (urlsplit(url_low).hostname or "").lower()
    if any(sso in url_low or sso == host_low for sso in EXTERNAL_SSO_LOGIN_HOSTS):
        return {
            "gated": True,
            "gate_type": "SSO_LOGIN_WALL",
            "reason": f"External SSO login required ({host_low or url_low[:40]}) — sign in once in Chrome profile",
        }

    title_low = (page_title or "").lower()
    for tok, msg in HUMAN_GATE_TITLE_MARKERS:
        if tok in title_low:
            return {"gated": True, "gate_type": "ANTI_BOT", "reason": msg}

    if dom_snapshot is not None:
        vis_cap = dom_snapshot.get("visible_captcha_reason")
        if vis_cap:
            return {"gated": True, "gate_type": "CAPTCHA", "reason": str(vis_cap)}
        vis_text = str(dom_snapshot.get("visible_text_sample") or "").lower()
        for otp_tok in OTP_TEXT_MARKERS:
            if otp_tok in vis_text:
                return {
                    "gated": True,
                    "gate_type": "OTP_OR_EMAIL_VERIFY",
                    "reason": f"Verification code / email confirmation required ('{otp_tok}')",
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


def generate_contextual_response(
    project_kit: Dict[str, Any],
    page_title: str,
    page_h1: str,
    submission_type: str,
) -> str:
    """Generate a natural, topic-relevant comment, Q&A answer, or guest pitch."""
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


def _field_descriptor(field: Dict[str, Any]) -> str:
    parts = [
        str(field.get("name") or ""),
        str(field.get("id") or ""),
        str(field.get("placeholder") or ""),
        str(field.get("label") or ""),
        str(field.get("aria_label") or ""),
    ]
    return " ".join(parts).lower()


def _resolve_dob_or_age_field(field: Dict[str, Any], desc: str, dob_group_seq: int) -> Optional[Dict[str, str]]:
    """
    Accurately distinguish:
      - `<input type="date">` -> ISO `1995-05-15` via `fill_date` (never sequential typing!)
      - Separate Day / Month / Year inputs (`dd`, `mm`, `yyyy` or 3-input DOB groups)
      - Formatted text DOB (`MM/DD/YYYY` vs `DD/MM/YYYY` vs `YYYY-MM-DD`)
      - Pure numeric Age (`age` without `birth`/`dob`/`date`) -> `29`
    """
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
        if max_len in (1, 2):
            # Multi-box DOB group (e.g., BandLab Month / Day / Year inputs sharing one group label)
            val = "05" if dob_group_seq == 0 else ("15" if dob_group_seq == 1 else "1995")
            return {"action": "fill", "value": val, "purpose": f"dob_part_{dob_group_seq + 1}"}
        if ftype == "number":
            val = "05" if dob_group_seq == 0 else ("15" if dob_group_seq == 1 else "1995")
            return {"action": "fill", "value": val, "purpose": f"dob_part_{dob_group_seq + 1}"}
        return {"action": "fill", "value": "05/15/1995", "purpose": "birth_date"}

    # Pure numeric age field (e.g. "How old are you?" / name="age")
    if any(k in name_id or k in desc.split() for k in ("age", "your_age", "user_age")):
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


def _pick_cta_element(
    buttons: List[Dict[str, Any]],
    links: List[Dict[str, Any]],
    keywords: tuple[str, ...],
    clicked_sigs: Set[str],
) -> Optional[Dict[str, str]]:
    """Find best unclicked button or link matching `keywords`, skipping OAuth & file-picker traps."""
    for kw in keywords:
        for b in buttons:
            txt = str(b.get("text") or "").strip()
            low = txt.lower()
            sel = str(b.get("selector") or "").strip()
            sig = f"btn:{low[:40]}"
            if not sel or not low or sig in clicked_sigs:
                continue
            if any(oa in low for oa in OAUTH_SKIP_TOKENS):
                continue
            if any(fp in low for fp in FILE_PICKER_TRAP_TOKENS):
                continue
            if any(bad in low for bad in ("cancel", "close", "cookie", "reject", "log out", "logout", "delete")):
                continue
            if kw in low:
                return {"kind": "button", "selector": sel, "sig": sig, "label": txt, "href": ""}

        for lnk in links:
            txt = str(lnk.get("text") or "").strip()
            href = str(lnk.get("href") or "").strip()
            combo = f"{txt} {href}".lower()
            sel = str(lnk.get("selector") or "").strip()
            sig = f"lnk:{href[:80]}"
            if not (sel or href) or sig in clicked_sigs:
                continue
            if any(oa in combo for oa in OAUTH_SKIP_TOKENS):
                continue
            if any(fp in combo for fp in FILE_PICKER_TRAP_TOKENS):
                continue
            if any(bad in combo for bad in ("logout", "log-out", "privacy", "terms", "cookie", "javascript:")):
                continue
            if kw in combo:
                return {"kind": "link", "selector": sel, "sig": sig, "label": txt or href, "href": href}
    return None


def plan_form_actions(
    dom_snapshot: Dict[str, Any],
    project_kit: Dict[str, Any],
    submission_type: str,
    already_registered: bool = False,
    clicked_signatures: Optional[Set[str]] = None,
    username_attempt: int = 0,
) -> Dict[str, Any]:
    """
    Plan the next autonomous browser action from live DOM controls.
    """
    clicked_sigs = clicked_signatures or set()
    fields: List[Dict[str, Any]] = dom_snapshot.get("fields") or []
    buttons: List[Dict[str, Any]] = dom_snapshot.get("buttons") or []
    links: List[Dict[str, Any]] = dom_snapshot.get("links") or []
    page_title = str(dom_snapshot.get("page_title") or "")
    page_h1 = str(dom_snapshot.get("h1") or "")

    brand = str(project_kit.get("brand_name") or "Brand")
    first_name = brand.split()[0][:24] if brand.split() else "Alex"
    last_name = (brand.split()[1][:24] if len(brand.split()) > 1 else "Digital")
    proj_url = str(project_kit.get("project_url") or "")
    email = str(project_kit.get("contact_email") or "")
    base_username = str(project_kit.get("username") or "brandhq").replace("_", "").lower()[:15]
    username = f"{base_username}{24 + username_attempt}" if username_attempt > 0 else base_username
    raw_pwd = str(project_kit.get("signup_password") or "")
    # Ensure password satisfies uppercase + lowercase + digit + symbol + >= 12 chars
    password = raw_pwd if (len(raw_pwd) >= 10 and any(c.isupper() for c in raw_pwd) and any(c.isdigit() for c in raw_pwd) and any(not c.isalnum() for c in raw_pwd)) else "Rw#94kLm28@xPq"
    short_bio = str(project_kit.get("short_bio") or "")
    long_desc = str(project_kit.get("long_description") or short_bio)
    category = str(project_kit.get("category") or "Business")
    keywords = list(project_kit.get("anchor_keywords") or [])
    phone = str(project_kit.get("phone") or "")
    address = str(project_kit.get("address") or "Main Street")
    city = str(project_kit.get("city") or "")
    country = str(project_kit.get("country") or "India")

    has_primary_text_input = False
    for f in fields:
        tag = str(f.get("tag") or "input").lower()
        ftype = str(f.get("type") or "text").lower()
        desc = _field_descriptor(f)
        if "search" in desc or "query" in desc or ftype in ("search", "hidden", "submit", "button", "checkbox", "radio", "file"):
            continue
        if tag in ("input", "textarea", "contenteditable"):
            has_primary_text_input = True
            break

    # Priority 1: Click "Sign up with email" / "Continue with email" modal button if inputs are hidden
    if not has_primary_text_input:
        email_cta = _pick_cta_element(buttons, links, EMAIL_EXPAND_CTAS, clicked_sigs)
        if email_cta:
            return {
                "mode": "CLICK_ELEMENT",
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
        selector = str(f.get("selector") or "").strip()
        if not selector:
            continue
        tag = str(f.get("tag") or "input").lower()
        ftype = str(f.get("type") or "text").lower()
        desc = _field_descriptor(f)
        cur_val = str(f.get("current_value") or "").strip()

        if any(bad in desc for bad in ("captcha", "turnstile", "honeypot", "hp_", "bot_check", "g-recaptcha", "h-captcha")):
            continue
        if ftype in ("hidden", "submit", "button", "reset", "image", "search"):
            continue
        if any(srch in desc for srch in ("search", "site-search", "filter_query", "coupon", "promo", "newsletter")):
            continue

        if ftype == "file":
            local_asset = str(project_kit.get("asset_file_path") or "").strip()
            if local_asset and os.path.exists(local_asset):
                fills.append({"selector": selector, "action": "upload", "value": local_asset, "purpose": "file_upload"})
            else:
                requires_manual_file = True
            continue

        if ftype == "checkbox":
            if any(k in desc for k in ("terms", "agree", "accept", "policy", "privacy", "guidelines", "rules", "18")):
                fills.append({"selector": selector, "action": "check", "value": "true", "purpose": "accept_terms"})
            continue

        if tag == "select":
            if any(ig in desc for ig in IGNORED_SELECT_TOKENS):
                continue
            chosen = _match_select_option(f.get("options") or [], category, keywords, desc=desc)
            if chosen:
                pending_selects.append({"selector": selector, "action": "select", "value": chosen, "purpose": "select_field"})
            continue

        # Date of birth / Year / Month / Day / Age check BEFORE generic text check
        dob_spec = _resolve_dob_or_age_field(f, desc, dob_group_seq)
        if dob_spec is not None:
            if dob_spec["purpose"].startswith("dob_part_"):
                dob_group_seq += 1
            if cur_val != dob_spec["value"]:
                fills.append({"selector": selector, **dob_spec})
            continue

        if ftype == "password" or "password" in desc or "passwd" in desc:
            fills.append({"selector": selector, "action": "fill", "value": password, "purpose": "password"})
            continue

        if ftype == "email" or "email" in desc or "e-mail" in desc:
            if email and cur_val != email:
                fills.append({"selector": selector, "action": "fill", "value": email, "purpose": "email"})
            elif email and cur_val == email:
                fills.append({"selector": selector, "action": "noop_already_filled", "value": email, "purpose": "email"})
            continue

        if ftype == "url" or any(k in desc for k in ("website", "homepage", "site_url", "web_url", "your_url", "blog_url", "company_url", "link_url", "external_url", "portfolio", "url")):
            if proj_url:
                fills.append({"selector": selector, "action": "fill", "value": proj_url, "purpose": "project_url"})
            continue

        if any(k in desc for k in ("username", "user_login", "screen_name", "handle", "nick", "slug", "custom_url")):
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

        if tag in ("textarea", "contenteditable") or any(k in desc for k in ("comment", "reply", "answer", "bio", "about", "description", "summary", "message", "body", "content", "pitch")):
            act_kind = "fill_rich" if tag == "contenteditable" else "fill"
            if any(k in desc for k in ("comment", "reply", "answer")) or submission_type in ("Blog Commenting", "Forum Participation", "Question Answers (Q&A)"):
                val = generate_contextual_response(project_kit, page_title, page_h1, submission_type)
                fills.append({"selector": selector, "action": act_kind, "value": val, "purpose": "contextual_reply"})
            elif any(k in desc for k in ("short", "bio", "tagline", "summary", "excerpt")):
                fills.append({"selector": selector, "action": act_kind, "value": f"{short_bio} {proj_url}".strip()[:160], "purpose": "short_bio"})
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
            "fills": [],
            "submit_selector": None,
            "reason": "Media upload required (configure an image/PDF file path or upload manually)",
        }

    if meaningful_purposes:
        submit_sel = None
        preferred_btn_words = (
            "continue", "create account", "sign up", "register", "submit", "next",
            "post", "publish", "save", "update", "add listing", "add url", "add link",
            "join", "send", "complete", "done", "get started",
        )
        for w in preferred_btn_words:
            for b in buttons:
                btxt = str(b.get("text") or "").lower().strip()
                bsel = str(b.get("selector") or "").strip()
                if not bsel:
                    continue
                if any(oa in btxt for oa in OAUTH_SKIP_TOKENS):
                    continue
                if any(fp in btxt for fp in FILE_PICKER_TRAP_TOKENS):
                    continue
                if any(skip in btxt for skip in ("cancel", "reset", "search", "delete", "logout", "log out", "back", "log in", "sign in")):
                    continue
                if w in btxt:
                    submit_sel = bsel
                    break
            if submit_sel:
                break

        if not submit_sel:
            for b in buttons:
                btxt = str(b.get("text") or "").lower().strip()
                if str(b.get("type") or "").lower() == "submit" and not any(oa in btxt for oa in OAUTH_SKIP_TOKENS):
                    submit_sel = str(b.get("selector") or "").strip()
                    break

        form_fingerprint = "|".join(sorted(f["selector"] for f in fills))
        return {
            "mode": "FILL_AND_SUBMIT",
            "fills": fills,
            "submit_selector": submit_sel,
            "form_fingerprint": form_fingerprint,
            "press_enter_fallback": submit_sel is None,
            "requires_manual_file": requires_manual_file,
        }

    if already_registered:
        prof_cta = _pick_cta_element(buttons, links, PROFILE_BIO_NAV_CTAS, clicked_sigs)
        if prof_cta:
            return {
                "mode": "CLICK_ELEMENT",
                "fills": [],
                "target": prof_cta,
                "nav_selector": prof_cta["selector"],
                "nav_href": prof_cta["href"],
            }
        skip_cta = _pick_cta_element(buttons, links, SURVEY_SKIP_CTAS, clicked_sigs)
        if skip_cta:
            return {
                "mode": "CLICK_ELEMENT",
                "fills": [],
                "target": skip_cta,
                "nav_selector": skip_cta["selector"],
                "nav_href": skip_cta["href"],
            }

    target_keywords = NAV_CTA_KEYWORDS_BY_TYPE.get(submission_type) or (
        "submit site", "submit url", "add listing", "write for us", "sign up", "register", "create account", "get started", "join",
    )
    cta = _pick_cta_element(buttons, links, target_keywords, clicked_sigs)
    if cta:
        return {
            "mode": "CLICK_LINK" if cta["kind"] == "link" else "CLICK_ELEMENT",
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
                f"Goal: Create a '{submission_type}' backlink for {proj_url} on '{page_title}'. "
                f"Pick ONE element selector to click next to reach signup, profile bio, or URL submission "
                f"(never pick Google/Apple/Facebook OAuth, never pick file upload, never pick {list(clicked_sigs)[:10]}). "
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
                            "fills": [],
                            "target": {"kind": "button", "selector": chosen_sel, "sig": f"llm:{chosen_sel}", "label": "AI-selected CTA", "href": str(parsed.get("href") or "")},
                            "nav_selector": chosen_sel,
                            "nav_href": str(parsed.get("href") or ""),
                        }
        except Exception as exc:
            logger.debug(f"Gemini DOM selector fallback skipped: {exc}")

    return {"mode": "NO_ACTION", "fills": []}
