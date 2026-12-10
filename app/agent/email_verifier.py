"""
LinkPilot AI — Optional IMAP Inbox Reader for Automatic OTP & Email Verification Links.
app/agent/email_verifier.py

Pure Python stdlib bridge (`imaplib` + `email`):
  - Works with Gmail App Passwords (`imap.gmail.com:993`) or any IMAP server via
    `--imap-password` / `LP_IMAP_PASSWORD` (`LP_IMAP_HOST`, `LP_IMAP_USER`).
  - Gracefully returns empty result when IMAP credentials are not configured, letting
    the visible Chrome runner wait for manual OTP/link completion automatically.
"""

from __future__ import annotations

import email as email_mod
import html as html_lib
import imaplib
import os
import re
import time
from email.header import decode_header
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

_VERIFY_URL_POSITIVE = (
    "verify",
    "confirm",
    "activate",
    "activation",
    "validation",
    "validate",
    "magic",
    "token=",
    "code=",
    "auth",
    "signin",
    "sign-in",
    "login",
    "complete",
)

_VERIFY_URL_NEGATIVE = (
    "unsubscribe",
    "privacy",
    "terms",
    "policy",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "linkedin.com",
    "youtube.com",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".css",
    "fonts.googleapis.com",
)


def infer_imap_host(email_addr: str, explicit_host: str = "") -> str:
    if explicit_host and explicit_host.strip():
        return explicit_host.strip()
    env_host = os.environ.get("LP_IMAP_HOST", "").strip()
    if env_host:
        return env_host
    dom = str(email_addr or "").lower().split("@")[-1].strip()
    if dom in ("gmail.com", "googlemail.com"):
        return "imap.gmail.com"
    if dom in ("outlook.com", "hotmail.com", "live.com"):
        return "outlook.office365.com"
    if dom in ("yahoo.com", "ymail.com"):
        return "imap.mail.yahoo.com"
    return f"imap.{dom}" if dom else ""


def extract_otp_and_verify_link_from_text(
    subject: str,
    body_text: str,
    body_html: str = "",
    target_domain: str = "",
    sender: str = "",
) -> Dict[str, Any]:
    """
    Extract either a 4-8 digit verification/OTP code or an account activation URL
    belonging to `target_domain` from raw email subject + text/HTML, with sender/domain confidence.
    """
    dom_clean = str(target_domain or "").lower().removeprefix("www.")
    dom_root = dom_clean.split(".")[0] if dom_clean else ""
    clean_html = html_lib.unescape(body_html or "")
    stripped_html = re.sub(r"<[^>]+>", " ", clean_html)
    combined_text = re.sub(r"\s+", " ", f"{subject} {body_text} {stripped_html}").strip()
    sender_low = str(sender or "").lower()
    subj_low = str(subject or "").lower()

    # 1. Extract verification URL candidates (prefer target domain links containing auth/verify tokens)
    raw_urls: List[str] = []
    for m in re.finditer(r'href=["\'](https?://[^"\'\s<>]+)["\']', clean_html, flags=re.IGNORECASE):
        raw_urls.append(m.group(1))
    for m in re.finditer(r"https?://[^\s<>\"'\)\]]+", f"{body_text} {stripped_html}"):
        raw_urls.append(m.group(0).rstrip(".,;)"))

    best_url: Optional[str] = None
    best_url_score = -999
    for u in raw_urls:
        u_low = u.lower()
        if any(neg in u_low for neg in _VERIFY_URL_NEGATIVE):
            continue
        host = (urlsplit(u_low).hostname or "").removeprefix("www.")
        score = 0
        if target_domain and (target_domain.lower().removeprefix("www.") in host or (dom_root and len(dom_root) >= 3 and dom_root in host)):
            score += 6
        if any(pos in u_low for pos in _VERIFY_URL_POSITIVE):
            score += 4
        if len(u) > 45:
            score += 1
        if score > best_url_score and score >= 4:
            best_url_score = score
            best_url = u

    # 2. Extract 4-8 digit OTP code near OTP/code phrasing (excluding calendar years 1990..2035)
    best_otp: Optional[str] = None
    contextual_patterns = (
        r"(?:verification code|verify code|security code|one-time code|one-time password|passcode|otp|pin|enter code|code is|code:)\D{0,24}\b([0-9]{4,8})\b",
        r"\b([0-9]{6})\b(?=\s+(?:is your|verification|to verify|expires))",
    )
    for pat in contextual_patterns:
        m = re.search(pat, combined_text, flags=re.IGNORECASE)
        if m:
            cand = m.group(1)
            if not (len(cand) == 4 and 1990 <= int(cand) <= 2035):
                best_otp = cand
                break

    if best_otp is None:
        # Standalone 6-digit token fallback when email subject/body clearly mentions OTP/verify
        if any(k in combined_text.lower() for k in ("otp", "verification code", "verify your email", "passcode", "one-time")):
            for cand in re.findall(r"\b([0-9]{6})\b", combined_text):
                if cand not in ("000000", "123456"):
                    best_otp = cand
                    break

    sender_match = bool(dom_clean and (dom_clean in sender_low or (len(dom_root) >= 4 and dom_root in sender_low)))
    subj_match = bool(dom_clean and (dom_clean in subj_low or (len(dom_root) >= 4 and dom_root in subj_low)))
    url_host = (urlsplit(best_url.lower()).hostname or "").removeprefix("www.") if best_url else ""
    url_match = bool(dom_clean and url_host and (dom_clean in url_host or (len(dom_root) >= 4 and dom_root in url_host)))

    domain_matched = (not dom_clean) or sender_match or subj_match or url_match
    confidence = "high" if domain_matched and (best_otp or best_url) else "low"

    return {
        "otp_code": best_otp,
        "verify_url": best_url,
        "domain_matched": domain_matched,
        "confidence": confidence,
    }


def _decode_mime_header(val: str) -> str:
    if not val:
        return ""
    parts = decode_header(val)
    out = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(str(chunk))
    return "".join(out)


def poll_inbox_for_verification(
    target_domain: str,
    email_addr: str = "",
    imap_password: str = "",
    imap_host: str = "",
    imap_port: int = 993,
    lookback_seconds: int = 420,
    min_timestamp: float = 0.0,
) -> Dict[str, Any]:
    """
    Inspect the latest inbox emails matching `target_domain` and return
    `{"otp_code": ..., "verify_url": ..., "subject": ..., "confidence": ...}` if found.
    Returns `{}` silently if IMAP credentials are unavailable or no confident match yet.
    """
    user = (email_addr or os.environ.get("LP_IMAP_USER", "")).strip()
    pwd = (imap_password or os.environ.get("LP_IMAP_PASSWORD", "")).strip()
    host = infer_imap_host(user, imap_host)
    if not user or not pwd or not host:
        return {}

    dom_clean = str(target_domain or "").lower().removeprefix("www.")
    dom_root = dom_clean.split(".")[0] if dom_clean else ""
    now_ts = time.time()

    mail = None
    try:
        mail = imaplib.IMAP4_SSL(host, int(os.environ.get("LP_IMAP_PORT", imap_port) or imap_port), timeout=8)
        mail.login(user, pwd)
        mail.select("INBOX", readonly=True)
        typ, msg_data = mail.search(None, "ALL")
        if typ != "OK" or not msg_data or not msg_data[0]:
            return {}
        msg_ids = msg_data[0].split()[-25:]
        for mid in reversed(msg_ids):
            f_typ, raw_msg = mail.fetch(mid, "(RFC822)")
            if f_typ != "OK" or not raw_msg or not isinstance(raw_msg[0], tuple):
                continue
            msg = email_mod.message_from_bytes(raw_msg[0][1])

            date_raw = msg.get("Date") or ""
            if date_raw:
                try:
                    dt = parsedate_to_datetime(date_raw)
                    if dt:
                        msg_ts = dt.timestamp()
                        if (now_ts - msg_ts) > lookback_seconds:
                            break
                        if min_timestamp and msg_ts < min_timestamp:
                            continue
                except Exception:
                    pass

            subj = _decode_mime_header(msg.get("Subject") or "")
            sender = _decode_mime_header(msg.get("From") or "").lower()
            body_text = ""
            body_html = ""
            if msg.is_multipart():
                for part in msg.walk():
                    ctype = part.get_content_type()
                    disp = str(part.get("Content-Disposition") or "").lower()
                    if "attachment" in disp:
                        continue
                    payload = part.get_payload(decode=True)
                    if not payload:
                        continue
                    charset = part.get_content_charset() or "utf-8"
                    decoded = payload.decode(charset, errors="replace")
                    if ctype == "text/plain" and not body_text:
                        body_text = decoded
                    elif ctype == "text/html" and not body_html:
                        body_html = decoded
            else:
                payload = msg.get_payload(decode=True)
                if payload:
                    decoded = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
                    if msg.get_content_type() == "text/html":
                        body_html = decoded
                    else:
                        body_text = decoded

            blob_low = f"{sender} {subj} {body_text}".lower()
            if dom_root and len(dom_root) >= 3 and dom_root not in blob_low and dom_clean not in blob_low:
                continue

            extracted = extract_otp_and_verify_link_from_text(
                subject=subj,
                body_text=body_text,
                body_html=body_html,
                target_domain=dom_clean,
                sender=sender,
            )
            if (extracted.get("otp_code") or extracted.get("verify_url")) and extracted.get("confidence") == "high":
                return {**extracted, "subject": subj}
    except Exception:
        return {}
    finally:
        if mail is not None:
            try:
                mail.logout()
            except Exception:
                pass
    return {}
