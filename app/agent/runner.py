"""
LinkPilot AI — Fully Autonomous Visible-Chrome Auth & Backlink Submission Runner.
app/agent/runner.py

Supports rock-solid Signup & Login workflows across real websites:
  - Extracts `form_idx`, `autocomplete`, `required`, and `[role="checkbox"]` so every
    Signup / Login / Confirm-Password / Email / Terms control is mapped accurately
  - Enforces user-supplied Email & Password (`--email` / `--password` or Campaign Kit)
  - Bidirectional Signup <-> Login state machine:
      * Already-registered email during Signup -> auto-switches to Log In with same credentials
      * Account-not-found during Login -> auto-switches to Sign Up / Create Account
      * Authenticated dashboard detected -> navigates straight to Edit Profile / Add Website
      * Email verification prompt detected -> logs clean status for inbox click
  - Atomic `locator.fill()`, SPA hydration polling, stuck-form loop breaker,
    clean `--no-sandbox`-free Chrome launch, and non-blocking queue progression.
"""

from __future__ import annotations

import hashlib
import importlib
import os
import re
import shutil
import sys
import tempfile
import time
import webbrowser
from typing import Any, Dict, List, Optional, Set
from urllib.parse import quote, urljoin, urlsplit

import httpx
from rich.console import Console
from rich.panel import Panel

from app.agent.dom_planner import (
    EMAIL_VERIFICATION_SENT_MARKERS,
    LOGIN_TO_SIGNUP_ERROR_MARKERS,
    PLATFORM_POST_AUTH_PATHS,
    SIGNUP_TO_LOGIN_ERROR_MARKERS,
    _match_select_option,
    analyze_page_error_and_action,
    classify_auth_screen,
    classify_auth_screen_detailed,
    classify_login_error,
    detect_human_verification_gate,
    detect_platform_family,
    is_logged_in_screen,
    plan_form_actions,
    validate_planned_action,
    verify_login_outcome,
)
from app.agent.backlink_strategy import (
    analyze_backlink_requirements,
    discover_live_backlink_type,
    generate_outreach_summary,
)
from app.agent.email_verifier import poll_inbox_for_verification
from app.agent.site_playbooks import (
    DEFAULT_PLAYBOOK_PATH,
    get_site_playbook,
    get_verified_password,
    is_playbook_stale,
    record_auth_attempt,
    record_playbook_failure,
    record_site_playbook,
)
from app.authority.submission_classifier import detect_submission_opportunity
from app.monitoring.logger import sanitize_exception

console = Console()

DOM_EXTRACTION_JS = """
() => {
  const formsList = Array.from(document.querySelectorAll('form'));
  function getFormIdx(el) {
    const f = el.closest('form');
    if (f) {
      const idx = formsList.indexOf(f);
      if (idx >= 0) return idx;
    }
    const fa = el.getAttribute('form');
    if (fa) {
      const targetForm = document.getElementById(fa);
      if (targetForm) {
        const idx = formsList.indexOf(targetForm);
        if (idx >= 0) return idx;
      }
    }
    return null;
  }
  function cssPath(el, idx, prefix) {
    if (el.id && /^[a-zA-Z][a-zA-Z0-9_\\-:.]*$/.test(el.id)) {
      return '#' + CSS.escape(el.id);
    }
    const attrName = 'data-lp-agent-id';
    const val = prefix + '_' + idx;
    el.setAttribute(attrName, val);
    return `[${attrName}="${val}"]`;
  }
  function isVisible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 4 || rect.height < 4) return false;
    const style = window.getComputedStyle(el);
    return style.visibility !== 'hidden' && style.display !== 'none' && Number(style.opacity || '1') > 0.05;
  }

  let captchaSolved = false;
  document.querySelectorAll('textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"], input[name="cf-turnstile-response"], input[name="g-recaptcha-response"], input[name="h-captcha-response"]').forEach(el => {
    if ((el.value || '').trim().length > 10) captchaSolved = true;
  });

  let visibleCaptchaReason = '';
  document.querySelectorAll('iframe, .cf-turnstile, .g-recaptcha, .h-captcha, altcha-widget').forEach(el => {
    if (visibleCaptchaReason || !isVisible(el)) return;
    const rect = el.getBoundingClientRect();
    const src = ((el.getAttribute('src') || '') + ' ' + (el.className || '')).toLowerCase();
    if (src.includes('recaptcha/api2/anchor') && src.includes('size=invisible')) return;
    if (el.closest('.grecaptcha-badge')) return;
    if (src.includes('recaptcha/api2/bframe') && rect.width > 200 && rect.height > 200) {
      visibleCaptchaReason = 'Google reCAPTCHA image challenge visible';
    } else if (captchaSolved) {
      return;
    } else if (src.includes('recaptcha/api2/anchor') && rect.width >= 240 && rect.height >= 60) {
      visibleCaptchaReason = 'Google reCAPTCHA checkbox visible';
    } else if ((src.includes('challenges.cloudflare.com') || src.includes('cf-turnstile')) && rect.width >= 180 && rect.height >= 40) {
      visibleCaptchaReason = 'Cloudflare Turnstile verification visible';
    } else if (src.includes('hcaptcha.com') || src.includes('h-captcha')) {
      visibleCaptchaReason = 'hCaptcha verification visible';
    } else if (el.tagName.toLowerCase() === 'altcha-widget') {
      visibleCaptchaReason = 'Altcha verification visible';
    } else if (src.includes('solvemedia') || src.includes('captcha')) {
      visibleCaptchaReason = 'Image CAPTCHA verification visible';
    }
  });
  if (!visibleCaptchaReason) {
    const capImg = document.querySelector('img[src*="captcha" i], img[alt*="captcha" i], [id*="solvemedia" i]');
    if (capImg && isVisible(capImg)) {
      visibleCaptchaReason = 'Image CAPTCHA verification visible';
    }
  }

  let hasOtpInputs = false;
  let otpFilledLen = 0;
  let singleDigitOtpCount = 0;
  let singleDigitFilled = 0;
  document.querySelectorAll('input').forEach(el => {
    if (el.id === 'lp-agent-hud' || el.closest('#lp-agent-hud')) return;
    if (!isVisible(el) || el.disabled || el.readOnly) return;
    const tp = (el.getAttribute('type') || 'text').toLowerCase();
    if (['hidden', 'submit', 'button', 'checkbox', 'radio', 'file', 'password', 'email'].includes(tp)) return;
    const desc = ((el.name || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('placeholder') || '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('autocomplete') || '')).toLowerCase();
    const maxLen = Number(el.getAttribute('maxlength') || 0);
    const valLen = String(el.value || '').trim().length;
    if (desc.includes('one-time-code') || /(?:^|[^a-z])(otp|verify.?code|verification.?code|security.?code|passcode|2fa|two.?factor|token)(?:[^a-z]|$)/i.test(desc)) {
      hasOtpInputs = true;
      otpFilledLen += valLen;
    } else if (maxLen === 1) {
      singleDigitOtpCount += 1;
      singleDigitFilled += valLen;
    }
  });
  if (singleDigitOtpCount >= 4) {
    hasOtpInputs = true;
    otpFilledLen += singleDigitFilled;
  }

  function queryAllDeep(root, selector) {
    const results = [];
    const seen = new Set();
    function walk(node) {
      if (!node || !node.querySelectorAll) return;
      node.querySelectorAll(selector).forEach(el => {
        if (!seen.has(el)) { seen.add(el); results.push(el); }
      });
      node.querySelectorAll('*').forEach(el => {
        if (el.shadowRoot) walk(el.shadowRoot);
      });
    }
    walk(root);
    return results;
  }

  const fields = [];
  queryAllDeep(document, 'input, textarea, select, [contenteditable="true"], [role="textbox"], [role="checkbox"], [role="radio"], [role="combobox"]').forEach((el, i) => {
    if (el.id === 'lp-agent-hud' || el.closest('#lp-agent-hud')) return;
    if (!isVisible(el) || el.disabled || el.readOnly) return;
    const tagRaw = el.tagName.toLowerCase();
    const roleAttr = (el.getAttribute('role') || '').toLowerCase();
    const isRich = el.getAttribute('contenteditable') === 'true' || (roleAttr === 'textbox' && !['input', 'textarea'].includes(tagRaw));
    const tag = isRich ? 'contenteditable' : tagRaw;

    let labelTxt = '';
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) labelTxt = lbl.innerText || '';
    }
    if (!labelTxt && el.closest('label')) {
      labelTxt = el.closest('label').innerText || '';
    }
    if (!labelTxt) {
      const prev = el.previousElementSibling;
      if (prev && ['label', 'span', 'div', 'p'].includes(prev.tagName.toLowerCase())) {
        labelTxt = (prev.innerText || '').slice(0, 80);
      }
    }
    if (!labelTxt && el.parentElement) {
      const pLbl = el.parentElement.querySelector('label, legend');
      if (pLbl) labelTxt = (pLbl.innerText || '').slice(0, 80);
    }

    let opts = [];
    if (tag === 'select') {
      opts = Array.from(el.options || []).slice(0, 50).map(o => ({ value: o.value, text: (o.innerText || '').trim() }));
    } else if (roleAttr === 'combobox') {
      const lbId = el.getAttribute('aria-controls') || el.getAttribute('aria-owns');
      const lb = lbId ? document.getElementById(lbId) : null;
      if (lb) {
        opts = Array.from(lb.querySelectorAll('[role="option"]')).slice(0, 50).map(o => ({
          value: o.getAttribute('data-value') || (o.innerText || '').trim(),
          text: (o.innerText || '').trim()
        }));
      }
    }
    const curVal = isRich ? (el.innerText || '').trim() : String(el.value || '').trim();
    const maxLen = Number(el.getAttribute('maxlength') || 0);

    fields.push({
      selector: cssPath(el, i, 'fld'),
      form_idx: getFormIdx(el),
      tag: tag,
      role: roleAttr,
      type: (el.getAttribute('type') || (roleAttr === 'checkbox' ? 'checkbox' : (roleAttr === 'radio' ? 'radio' : (tag === 'textarea' ? 'textarea' : 'text')))).toLowerCase(),
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || '',
      aria_label: el.getAttribute('aria-label') || '',
      autocomplete: el.getAttribute('autocomplete') || '',
      accept: el.getAttribute('accept') || '',
      required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
      checked: Boolean(el.checked || el.getAttribute('aria-checked') === 'true'),
      label: labelTxt.replace(/\\s+/g, ' ').trim().slice(0, 120),
      current_value: curVal.slice(0, 140),
      maxlength: Number.isFinite(maxLen) && maxLen > 0 ? maxLen : 0,
      options: opts
    });
  });

  const buttons = [];
  document.querySelectorAll('button, input[type="submit"], input[type="button"], a[role="button"], div[role="button"], span[role="button"], div[role="link"], a[role="link"], li[data-identifier], div[data-identifier], div[data-email]').forEach((el, i) => {
    if (el.closest('#lp-agent-hud') || !isVisible(el) || el.disabled) return;
    if (el.getAttribute('aria-disabled') === 'true') return;
    const rawTxt = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('data-identifier') || el.getAttribute('data-email') || '').replace(/\\s+/g, ' ').trim();
    if (!rawTxt || rawTxt.length > 110) return;
    buttons.push({
      selector: cssPath(el, i, 'btn'),
      form_idx: getFormIdx(el),
      type: (el.getAttribute('type') || 'button').toLowerCase(),
      text: rawTxt
    });
  });

  const links = [];
  document.querySelectorAll('a[href]').forEach((el, i) => {
    if (el.closest('#lp-agent-hud') || !isVisible(el)) return;
    const href = (el.getAttribute('href') || '').trim();
    const txt = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').replace(/\\s+/g, ' ').trim();
    if (!href || href.startsWith('#') || href.startsWith('javascript:') || href.startsWith('mailto:') || href.startsWith('tel:')) return;
    if (links.length < 140) {
      links.push({
        selector: cssPath(el, i, 'lnk'),
        href: href,
        text: txt.slice(0, 90)
      });
    }
  });

  const validationErrors = [];
  queryAllDeep(document, '[role="alert"], [aria-live="assertive"], [aria-live="polite"], .error, .error-message, .invalid-feedback, .field-error, .alert-danger, .alert-error, .toast, .notification, .text-danger, .text-red-500, .text-red-600, .help-block, .form-error, .ant-form-item-explain-error, .MuiFormHelperText-root.Mui-error, [data-test-id*="error"]').forEach(el => {
    if (!isVisible(el)) return;
    if (el.closest('select, [role="listbox"], [role="combobox"], [role="menu"]')) return;
    const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
    if (/^(english|español|français|deutsch|हिन्दी|português|italiano)\b/i.test(t) && t.length < 40) return;
    if (t && t.length >= 4 && t.length <= 200 && !validationErrors.includes(t)) {
      validationErrors.push(t);
    }
  });
  queryAllDeep(document, 'input:invalid, textarea:invalid, select:invalid').forEach(el => {
    if (!isVisible(el)) return;
    const vm = (el.validationMessage || '').trim();
    if (vm && !validationErrors.includes(vm)) {
      validationErrors.push(vm);
    }
  });

  const h1El = document.querySelector('h1');
  const bodySample = (document.body ? (document.body.innerText || '') : '').replace(/\\s+/g, ' ').slice(0, 2800);
  return {
    page_title: document.title || '',
    h1: h1El ? (h1El.innerText || '').trim().slice(0, 140) : '',
    visible_captcha_reason: visibleCaptchaReason,
    captcha_solved: captchaSolved,
    has_otp_inputs: hasOtpInputs,
    otp_filled_len: otpFilledLen,
    skip_requested: Boolean(window.__lpSkipTask),
    mail_verified_clicked: Boolean(window.__lpMailVerified),
    visible_text_sample: bodySample,
    validation_errors: validationErrors.slice(0, 5),
    fields: fields,
    buttons: buttons,
    links: links
  };
}
"""

COOKIE_DISMISS_JS = """
() => {
  const acceptPatterns = /^(accept|accept all|allow all|agree|i agree|got it|ok|okay|accept cookies)$/i;
  const candidates = document.querySelectorAll('button, [role="button"], a');
  for (const el of candidates) {
    const txt = (el.innerText || el.value || '').trim();
    if (!txt || txt.length > 26) continue;
    const ctx = ((el.id || '') + ' ' + (el.className || '') + ' ' + ((el.parentElement && el.parentElement.className) || '')).toLowerCase();
    if (acceptPatterns.test(txt) && (ctx.includes('cookie') || ctx.includes('consent') || ctx.includes('gdpr') || ctx.includes('banner') || txt.toLowerCase().includes('cookie'))) {
      try { el.click(); return true; } catch (_e) {}
    }
  }
  return false;
}
"""

SUBMISSION_SUCCESS_PHRASES = (
    "thank you",
    "thanks for",
    "check your email",
    "verify your email",
    "confirmation email",
    "sent a link to",
    "awaiting moderation",
    "your comment is awaiting",
    "successfully submitted",
    "successfully registered",
    "user successfully registered",
    "registration successful",
    "account created",
    "welcome to",
    "onboarding",
)


def _update_browser_hud(
    page: Any,
    title: str,
    detail: str,
    color: str = "#4f46e5",
    show_skip: bool = False,
    show_verified_btn: bool = False,
    show_teach: bool = False,
) -> None:
    try:
        page.evaluate(
            """([t, d, c, sk, vb, tc]) => {
              let hud = document.getElementById('lp-agent-hud');
              if (!hud) {
                hud = document.createElement('div');
                hud.id = 'lp-agent-hud';
                hud.style.cssText = 'position:fixed;top:12px;right:12px;z-index:2147483647;background:#0f172a;color:#f8fafc;padding:10px 14px;border-radius:12px;font-family:system-ui,-apple-system,sans-serif;font-size:12px;line-height:1.4;box-shadow:0 10px 25px rgba(0,0,0,0.35);border-left:4px solid ' + c + ';max-width:400px;pointer-events:none;';
                document.documentElement.appendChild(hud);
              }
              hud.style.borderLeftColor = c;
              let actionsHtml = '';
              if (vb || sk || tc) {
                actionsHtml = '<div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap;">';
                if (tc) {
                  actionsHtml += '<button id="lp-hud-teach-resume" type="button" style="pointer-events:auto;cursor:pointer;background:#0284c7;color:#ffffff;border:none;border-radius:6px;padding:4px 10px;font-size:11px;font-weight:700;">▶ Agent Resume</button>';
                  actionsHtml += '<button id="lp-hud-teach-done" type="button" style="pointer-events:auto;cursor:pointer;background:#16a34a;color:#ffffff;border:none;border-radius:6px;padding:4px 10px;font-size:11px;font-weight:700;">✓ Done & Next</button>';
                }
                if (vb) {
                  actionsHtml += '<button id="lp-hud-verified-btn" type="button" style="pointer-events:auto;cursor:pointer;background:#16a34a;color:#ffffff;border:none;border-radius:6px;padding:4px 10px;font-size:11px;font-weight:700;">Mail Verified — Continue</button>';
                }
                if (sk) {
                  actionsHtml += '<button id="lp-hud-skip-btn" type="button" style="pointer-events:auto;cursor:pointer;background:#334155;color:#f8fafc;border:1px solid #475569;border-radius:6px;padding:4px 10px;font-size:11px;font-weight:600;">Skip Site</button>';
                }
                actionsHtml += '</div>';
              }
              hud.innerHTML = '<div style="font-weight:700;color:#bef264;">🤖 ' + t + '</div><div style="color:#cbd5e1;margin-top:2px;">' + d + '</div>' + actionsHtml;
              const vBtn = document.getElementById('lp-hud-verified-btn');
              if (vBtn) {
                vBtn.onclick = () => { window.__lpMailVerified = true; };
              }
              const sBtn = document.getElementById('lp-hud-skip-btn');
              if (sBtn) {
                sBtn.onclick = () => { window.__lpSkipTask = true; };
              }
              const trBtn = document.getElementById('lp-hud-teach-resume');
              if (trBtn) {
                trBtn.onclick = () => { window.__lpTeachAction = 'resume'; };
              }
              const tdBtn = document.getElementById('lp-hud-teach-done');
              if (tdBtn) {
                tdBtn.onclick = () => { window.__lpTeachAction = 'done'; };
              }
            }""",
            [title[:80], detail[:170], color, bool(show_skip), bool(show_verified_btn), bool(show_teach)],
        )
    except Exception:
        pass


def _highlight_element(page: Any, selector: str) -> None:
    try:
        page.evaluate(
            """(sel) => {
              const el = document.querySelector(sel);
              if (el) {
                el.scrollIntoView({ behavior: 'instant', block: 'center' });
                el.style.outline = '2.5px solid #6366f1';
                el.style.outlineOffset = '2px';
              }
            }""",
            selector,
        )
    except Exception:
        pass


def _resolve_semantic_locator(
    page: Any,
    selector: str,
    label_hint: str = "",
    role_hint: str = "",
) -> Any:
    """
    Prefer Playwright accessible locators (`get_by_label` / `get_by_role`) when they
    uniquely identify a single visible control, then fall back to the inspected CSS selector.
    """
    lbl = str(label_hint or "").strip()
    if lbl:
        try:
            if role_hint in ("button", "link") and hasattr(page, "get_by_role"):
                cand = page.get_by_role(role_hint, name=lbl, exact=True)
                if cand.count() == 1 and cand.first.is_visible():
                    return cand.first
            elif not role_hint and hasattr(page, "get_by_label"):
                cand = page.get_by_label(lbl, exact=True)
                if cand.count() == 1 and cand.first.is_visible():
                    return cand.first
        except Exception:
            pass
    return page.locator(selector).first


def _fill_field_atomic(page: Any, selector: str, value: str, action_type: str = "fill", label_hint: str = "") -> bool:
    _highlight_element(page, selector)
    loc = _resolve_semantic_locator(page, selector, label_hint=label_hint)
    try:
        if action_type == "fill_date":
            loc.fill(value, timeout=3500)
        elif action_type == "fill_rich":
            loc.click(timeout=3000)
            page.keyboard.press("Meta+A" if sys.platform == "darwin" else "Control+A")
            page.keyboard.press("Backspace")
            page.keyboard.insert_text(value)
        else:
            loc.click(timeout=2500)
            loc.fill(value, timeout=3500)

        page.evaluate(
            """(sel) => {
              const el = document.querySelector(sel);
              if (!el) return;
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
              el.dispatchEvent(new Event('blur', { bubbles: true }));
            }""",
            selector,
        )
        return True
    except Exception:
        try:
            loc.fill(value, timeout=2500)
            return True
        except Exception:
            return False


def _wait_for_spa_hydration(page: Any, max_wait_ms: int = 4200) -> Dict[str, Any]:
    deadline = time.time() + (max_wait_ms / 1000.0)
    last_snap: Dict[str, Any] = {
        "fields": [], "buttons": [], "links": [], "page_title": "",
        "h1": "", "validation_errors": [], "visible_text_sample": "",
    }
    while True:
        try:
            last_snap = page.evaluate(DOM_EXTRACTION_JS)
        except Exception:
            return last_snap
        if last_snap.get("fields") or len(last_snap.get("buttons") or []) >= 2 or time.time() >= deadline:
            return last_snap
        try:
            page.wait_for_timeout(700)
        except Exception:
            return last_snap


class AgentApiClient:
    """HTTP bridge syncing the local Chrome runner with the Web Dashboard server."""

    def __init__(self, server_url: str, api_token: str = "", worker_id: str = ""):
        self.base_url = server_url.rstrip("/")
        self.worker_id = worker_id
        from app.config.settings import settings
        token = (
            api_token
            or os.environ.get("LINKPILOT_AGENT_API_TOKEN", "")
            or os.environ.get("LP_AGENT_API_TOKEN", "")
            or getattr(settings, "LINKPILOT_AGENT_API_TOKEN", "")
        ).strip()
        headers: Dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if worker_id:
            headers["X-Worker-Id"] = worker_id
        self.http = httpx.Client(timeout=20.0, follow_redirects=True, headers=headers)

    def get_campaign(self, campaign_id: str) -> Dict[str, Any]:
        resp = self.http.get(f"{self.base_url}/api/agent/campaigns/{campaign_id}")
        resp.raise_for_status()
        return resp.json()

    def download_asset(self, asset_id: str, dest_dir: str) -> str:
        safe_id = os.path.basename(str(asset_id or "").strip())
        if not safe_id:
            return ""
        dest_path = os.path.join(dest_dir, safe_id)
        if os.path.exists(dest_path):
            return dest_path
        try:
            resp = self.http.get(f"{self.base_url}/api/agent/assets/{safe_id}")
            if resp.status_code != 200 or not resp.content:
                return ""
            os.makedirs(dest_dir, exist_ok=True)
            with open(dest_path, "wb") as fh:
                fh.write(resp.content)
            return dest_path
        except Exception:
            return ""

    def claim_next_task(self, campaign_id: str, worker_id: str) -> Dict[str, Any]:
        self.worker_id = worker_id
        resp = self.http.post(
            f"{self.base_url}/api/agent/next-task",
            json={"campaign_id": campaign_id, "worker_id": worker_id},
        )
        resp.raise_for_status()
        return resp.json()

    def reset_unfinished(self, campaign_id: str, include_submitted: bool = False) -> Dict[str, Any]:
        resp = self.http.post(
            f"{self.base_url}/api/agent/reset-tasks",
            json={"campaign_id": campaign_id, "include_submitted": bool(include_submitted)},
        )
        resp.raise_for_status()
        return resp.json()

    def update_task(
        self,
        campaign_id: str,
        task_id: str,
        status: str,
        submitted_backlink_url: str = "",
        notes: str = "",
        log_line: str = "",
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "campaign_id": campaign_id,
            "task_id": task_id,
            "status": status,
            "submitted_backlink_url": submitted_backlink_url,
            "notes": notes,
            "log_line": log_line,
        }
        if self.worker_id:
            payload["worker_id"] = self.worker_id
        resp = self.http.post(
            f"{self.base_url}/api/agent/update-task",
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()


AUTH_PROBE_PATHS: tuple[str, ...] = (
    "/register",
    "/signup",
    "/sign-up",
    "/create-account",
    "/users/sign_up",
    "/account/register",
    "/login",
    "/sign-in",
    "/users/sign_in",
    "/account/login",
    "/post-ad",
    "/submit-site",
)


def _find_otp_submit_selector(snap: Dict[str, Any]) -> Optional[str]:
    """Find the most likely Verify / Continue / Submit button on an OTP screen."""
    buttons = snap.get("buttons") or []
    for kw in ("verify", "confirm", "continue", "submit", "next", "sign in", "log in", "complete"):
        for b in buttons:
            btxt = str(b.get("text") or "").lower().strip()
            bsel = str(b.get("selector") or "").strip()
            if bsel and kw in btxt and not any(bad in btxt for bad in ("resend", "cancel", "back", "change")):
                return bsel
    for b in buttons:
        bsel = str(b.get("selector") or "").strip()
        if bsel and str(b.get("type") or "").lower() == "submit":
            return bsel
    return None


def _probe_direct_auth_url(
    context: Any,
    page: Any,
    current_url: str,
    tried_origins: Set[str],
) -> Optional[str]:
    """
    When homepage lacks visible auth links (or menu is hidden in JS drawer),
    quickly probe common auth/register/login paths on the same origin.
    """
    parsed = urlsplit(current_url)
    if not parsed.scheme or not parsed.netloc:
        return None
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin in tried_origins:
        return None
    tried_origins.add(origin)

    cur_norm = current_url.rstrip("/")
    req_ctx = getattr(context, "request", None)
    if req_ctx is None:
        return None

    candidates: List[str] = []
    # Only fall back to origin root `/` when started on a non-auth subpage (never wipe out #/login or /admin auth screens!)
    cur_low = current_url.lower()
    already_on_auth_screen = any(tok in cur_low for tok in ("/login", "/signin", "/register", "/signup", "/admin", "#/login", "#/register", "#/signup"))
    if parsed.path not in ("", "/") and not already_on_auth_screen:
        candidates.append(f"{origin}/")
    candidates.extend(f"{origin}{rel_path}" for rel_path in AUTH_PROBE_PATHS)

    for cand in candidates:
        if cand.rstrip("/") == cur_norm:
            continue
        try:
            resp = req_ctx.get(cand, timeout=3200)
            if resp.status >= 400:
                continue
            final_u = str(resp.url or cand)
            if final_u.rstrip("/") == cur_norm:
                continue
            body_low = (resp.text() or "")[:40_000].lower()
            is_spa_shell = any(tok in body_low for tok in ('id="root"', 'id="app"', 'id="__next"', "window.__", "<script"))
            has_auth_hint = any(
                tok in body_low
                for tok in (
                    'type="password"', "type='password'", 'type="email"', "type='email'",
                    "create account", "sign in", "log in", "register", "sign up",
                )
            )
            if ("<input" in body_low and has_auth_hint) or (cand != f"{origin}/" and is_spa_shell):
                return final_u
        except Exception:
            continue
    return None


def _probe_post_auth_dashboard_url(
    context: Any,
    current_url: str,
    platform_family: str,
    tried_post_origins: Set[str],
    playbook_profile_url: str = "",
) -> Optional[str]:
    """When logged in on a homepage/dashboard without visible Edit Profile CTA, probe platform profile/post URLs."""
    parsed = urlsplit(current_url)
    if not parsed.scheme or not parsed.netloc:
        return None
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin in tried_post_origins:
        return None
    tried_post_origins.add(origin)

    cur_norm = current_url.rstrip("/")
    candidates: List[str] = []
    if playbook_profile_url and playbook_profile_url.rstrip("/") != cur_norm:
        candidates.append(playbook_profile_url)
    for rel in PLATFORM_POST_AUTH_PATHS.get(platform_family, PLATFORM_POST_AUTH_PATHS["generic"]):
        candidates.append(f"{origin}{rel}")

    req_ctx = getattr(context, "request", None)
    if req_ctx is None:
        return None

    for cand in candidates:
        if cand.rstrip("/") == cur_norm:
            continue
        try:
            resp = req_ctx.get(cand, timeout=3200)
            if resp.status >= 400:
                continue
            final_u = str(resp.url or cand)
            if final_u.rstrip("/") == cur_norm:
                continue
            body_low = (resp.text() or "")[:40_000].lower()
            if "<input" in body_low or "<textarea" in body_low:
                if any(k in body_low for k in ("website", "homepage", "about", "bio", "signature", "profile", "title", "description")):
                    return final_u
        except Exception:
            continue
    return None


def _fill_otp_code_in_page(page: Any, otp_code: str) -> bool:
    """Fill extracted OTP digits into either one OTP box or multi-digit 1-char boxes."""
    if not otp_code:
        return False
    try:
        return bool(
            page.evaluate(
                """(code) => {
                  const isVis = (el) => {
                    const r = el.getBoundingClientRect();
                    return r.width >= 4 && r.height >= 4;
                  };
                  const inputs = Array.from(document.querySelectorAll('input')).filter(el => {
                    if (!isVis(el) || el.disabled || el.readOnly) return false;
                    const tp = (el.getAttribute('type') || 'text').toLowerCase();
                    return !['hidden', 'submit', 'button', 'checkbox', 'radio', 'file', 'password', 'email'].includes(tp);
                  });
                  const oneDigit = inputs.filter(el => Number(el.getAttribute('maxlength') || 0) === 1);
                  if (oneDigit.length >= code.length && code.length >= 4) {
                    for (let i = 0; i < code.length; i++) {
                      oneDigit[i].value = code[i];
                      oneDigit[i].dispatchEvent(new Event('input', { bubbles: true }));
                      oneDigit[i].dispatchEvent(new Event('change', { bubbles: true }));
                    }
                    return true;
                  }
                  const target = inputs.find(el => {
                    const d = ((el.name || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('placeholder') || '') + ' ' + (el.getAttribute('autocomplete') || '')).toLowerCase();
                    return d.includes('one-time-code') || /(otp|code|pin|2fa|token)/i.test(d);
                  }) || inputs[0];
                  if (!target) return false;
                  target.value = code;
                  target.dispatchEvent(new Event('input', { bubbles: true }));
                  target.dispatchEvent(new Event('change', { bubbles: true }));
                  return true;
                }""",
                otp_code,
            )
        )
    except Exception:
        return False


def _wait_or_prompt_on_gate(
    page: Any,
    gate: Dict[str, Any],
    task_label: str,
    interactive: bool,
    skip_gated: bool = False,
    gate_wait_seconds: int = 600,
    target_domain: str = "",
    auth_email: str = "",
    imap_password: str = "",
) -> str:
    reason = str(gate.get("reason") or "Verification required")
    gate_type = str(gate.get("gate_type") or "")

    # Fast unattended skip mode when user explicitly passed `--skip-gated`
    if skip_gated:
        if gate_type == "SSO_LOGIN_WALL":
            return "defer"
        short_deadline = time.time() + 12
        console.print(f"[yellow]⏸ {reason} — waiting 12s before auto-advancing (--skip-gated)...[/yellow]")
        while time.time() < short_deadline:
            rem = max(1, int(short_deadline - time.time()))
            _update_browser_hud(
                page,
                task_label,
                f"{reason}. Complete in {rem}s or auto-advancing...",
                color="#f59e0b",
                show_skip=True,
            )
            page.wait_for_timeout(1500)
            try:
                snap = page.evaluate(DOM_EXTRACTION_JS)
                if snap.get("skip_requested"):
                    page.evaluate("() => { window.__lpSkipTask = false; }")
                    return "skip"
                g = detect_human_verification_gate("", page.url, page.title(), dom_snapshot=snap)
                if not g["gated"]:
                    console.print("[green]✓ Verification cleared — resuming automation![/green]")
                    return "cleared"
            except Exception:
                break
        return "defer"

    if interactive and sys.stdin.isatty():
        console.print(
            Panel(
                f"[bold yellow]Human Action Needed in Chrome[/bold yellow]\n"
                f"Reason: {reason}\nURL: [cyan]{page.url}[/cyan]\n"
                "Complete in Chrome then press [Enter], type 'done' if submitted, or 's' to skip.",
                border_style="yellow",
            )
        )
        ans = input("Action ([Enter]=continue / done / s=skip): ").strip().lower()
        if ans in ("s", "skip"):
            return "skip"
        if ans in ("d", "done"):
            return "done"
        return "cleared"

    # Wait-Until-Done Auto-Resume Mode:
    # Polls Chrome every ~0.9s for CAPTCHA tick, Cloudflare clearance, Google SSO redirect, or OTP input completion!
    console.print(
        f"[bold yellow]⏸ Waiting for manual work in Chrome:[/bold yellow] {reason} "
        f"(Auto-resumes immediately once finished; click 'Skip Site' in HUD to skip)"
    )
    deadline = time.time() + gate_wait_seconds
    last_otp_len = 0
    otp_stable_ticks = 0
    otp_auto_submitted = False
    last_imap_poll_ts = 0.0
    imap_active = bool((imap_password or os.environ.get("LP_IMAP_PASSWORD", "")).strip() and target_domain and gate_type == "OTP_OR_EMAIL_VERIFY")

    while time.time() < deadline:
        rem = max(1, int(deadline - time.time()))
        _update_browser_hud(
            page,
            task_label,
            f"MANUAL STEP: {reason}. Complete in Chrome — auto-resumes! ({rem}s)",
            color="#f59e0b",
            show_skip=True,
        )
        page.wait_for_timeout(900)
        if imap_active and (time.time() - last_imap_poll_ts) >= 4.5:
            last_imap_poll_ts = time.time()
            inbox_hit = poll_inbox_for_verification(
                target_domain=target_domain,
                email_addr=auth_email,
                imap_password=imap_password,
            )
            if inbox_hit.get("otp_code"):
                if _fill_otp_code_in_page(page, str(inbox_hit["otp_code"])):
                    console.print("  [bold green]↳ Auto-filled verification OTP from inbox![/bold green]")
            elif inbox_hit.get("verify_url"):
                console.print(f"  [bold green]↳ Opening email verification link from inbox...[/bold green]")
                if _navigate_resilient(page, str(inbox_hit["verify_url"]), ""):
                    return "cleared"
        try:
            snap = page.evaluate(DOM_EXTRACTION_JS)
        except Exception:
            # Page mid-navigation after user clicked/submitted in Chrome — wait briefly & retry!
            page.wait_for_timeout(1200)
            try:
                snap = page.evaluate(DOM_EXTRACTION_JS)
            except Exception:
                continue

        if snap.get("skip_requested"):
            try:
                page.evaluate("() => { window.__lpSkipTask = false; }")
            except Exception:
                pass
            console.print("[yellow]⏭ Skipped via Chrome HUD button -> advancing to next URL[/yellow]")
            return "skip"

        cur_otp_len = int(snap.get("otp_filled_len") or 0)
        if cur_otp_len >= 4 and not otp_auto_submitted:
            if cur_otp_len == last_otp_len:
                otp_stable_ticks += 1
            else:
                last_otp_len = cur_otp_len
                otp_stable_ticks = 0

            # Once OTP digits stay stable for ~1.8s (2 ticks), auto-click Verify/Continue if still on OTP page
            if otp_stable_ticks >= 2:
                verify_sel = _find_otp_submit_selector(snap)
                url_before_otp = page.url
                clicked_otp_btn = False
                if verify_sel:
                    try:
                        _highlight_element(page, verify_sel)
                        page.locator(verify_sel).first.click(timeout=3500)
                        clicked_otp_btn = True
                    except Exception:
                        clicked_otp_btn = False
                if not clicked_otp_btn:
                    try:
                        page.keyboard.press("Enter")
                        clicked_otp_btn = True
                    except Exception:
                        pass
                otp_auto_submitted = True
                if clicked_otp_btn:
                    console.print("  [green]↳ OTP detected — auto-submitted verification code, waiting for navigation...[/green]")
                    page.wait_for_timeout(2200)
                    try:
                        snap = page.evaluate(DOM_EXTRACTION_JS)
                    except Exception:
                        pass
                    if page.url != url_before_otp:
                        console.print("[bold green]✓ OTP verified — resuming automation automatically![/bold green]")
                        return "cleared"

        try:
            g = detect_human_verification_gate("", page.url, page.title(), dom_snapshot=snap)
        except Exception:
            continue
        if not g["gated"]:
            console.print("[bold green]✓ Manual verification completed — resuming automation automatically![/bold green]")
            return "cleared"

    return "defer"


def _verify_live_backlink_in_html(html_text: str, project_kit: Dict[str, Any], page_url: str = "") -> bool:
    """
    Verify that `project_kit['domain_name']` appears in a real rendered <a> href or visible body text
    (never from <input>, <textarea>, [contenteditable], <script>, <style>, or <meta> tags, and
    never on draft/editor URLs like /new-story or when an error banner is active).
    """
    proj_domain = str(project_kit.get("domain_name") or "").lower().strip().removeprefix("www.")
    if not proj_domain or not html_text:
        return False
    url_low = (page_url or "").lower()
    if any(ed in url_low for ed in ("/new-story", "/compose", "/post-ad", "/add-listing", "/submit", "/edit-profile", "/settings/profile")):
        return False
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html_text[:350_000], "lxml")
        for a in soup.find_all("a", href=True):
            if a.find_parent(attrs={"contenteditable": "true"}):
                continue
            href = str(a.get("href") or "").lower()
            if proj_domain in href:
                return True
        for tag in soup.find_all(["script", "style", "input", "textarea", "meta", "noscript"]):
            tag.decompose()
        for ed in soup.find_all(attrs={"contenteditable": "true"}):
            ed.decompose()
        for tb in soup.find_all(attrs={"role": "textbox"}):
            tb.decompose()
        vis_txt = (soup.body.get_text(" ", strip=True) if soup.body else soup.get_text(" ", strip=True)).lower()
        return f"//{proj_domain}" in vis_txt or f".{proj_domain}" in vis_txt
    except Exception:
        return False


def _navigate_resilient_with_status(page: Any, primary_url: str, fallback_url: str) -> tuple[bool, int]:
    candidates: List[str] = [primary_url]
    if fallback_url and fallback_url.rstrip("/") != primary_url.rstrip("/"):
        candidates.append(fallback_url)

    last_status = 200
    for idx, url in enumerate(candidates):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=18000)
            page.wait_for_timeout(1200)
            if resp is not None:
                last_status = int(resp.status)
                if last_status in (403, 429):
                    return (True, last_status)
                if last_status in (404, 410, 500, 502) and idx + 1 < len(candidates):
                    continue
            return (True, last_status)
        except Exception:
            try:
                resp2 = page.goto(url, wait_until="commit", timeout=12000)
                page.wait_for_timeout(2000)
                if resp2 is not None:
                    last_status = int(resp2.status)
                return (True, last_status)
            except Exception:
                continue
    return (False, last_status)


def _navigate_resilient(page: Any, primary_url: str, fallback_url: str) -> bool:
    ok, _status = _navigate_resilient_with_status(page, primary_url, fallback_url)
    return ok


def _has_google_session_cookies(context: Any) -> bool:
    """Detect whether the persistent Chrome profile already has an active Google session."""
    try:
        cookies = context.cookies(["https://accounts.google.com", "https://google.com"])
        names = {str(c.get("name") or "") for c in (cookies or [])}
        return bool(names & {"SID", "SAPISID", "APISID", "__Secure-1PSID", "__Secure-3PSID"})
    except Exception:
        return False


def _ensure_google_signin_if_requested(
    context: Any,
    page: Any,
    expected_email: str = "",
    wait_seconds: int = 300,
) -> bool:
    """
    When user explicitly enables `--google-oauth` and Chrome has no active Google session yet,
    open `accounts.google.com` for `expected_email` and wait for the user to sign in manually
    in visible Chrome (never automates Google passwords). Returns True if Google session is active.
    """
    if _has_google_session_cookies(context):
        return True
    norm_email = str(expected_email or "").strip()
    target_label = f" ({norm_email})" if norm_email else ""
    console.print(
        f"[bold yellow]⏸ Google Sign-In requested (--google-oauth):[/bold yellow] "
        f"Please sign into your project Google account{target_label} in the open Chrome window. "
        "Automation will start automatically once signed in (or click 'Skip Site' in HUD to continue without Google)."
    )
    signin_url = (
        f"https://accounts.google.com/AccountChooser?Email={quote(norm_email)}"
        if norm_email
        else "https://accounts.google.com/"
    )
    _navigate_resilient(page, signin_url, "")
    if norm_email:
        try:
            email_loc = page.locator('input[type="email"]:visible').first
            if email_loc.count() > 0 and not (email_loc.input_value() or "").strip():
                email_loc.fill(norm_email)
        except Exception:
            pass
    hud_msg = (
        f"Sign into Google account: {norm_email}"
        if norm_email
        else "Sign into your Google account in Chrome to enable Continue with Google"
    )
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if _has_google_session_cookies(context):
            console.print(
                f"[bold green]✓ Google account{target_label} signed in — starting campaign with Continue with Google![/bold green]"
            )
            return True
        rem = max(1, int(deadline - time.time()))
        _update_browser_hud(
            page,
            "Google Sign-In Setup",
            f"{hud_msg} ({rem}s)",
            color="#0284c7",
            show_skip=True,
        )
        page.wait_for_timeout(1000)
        try:
            if page.evaluate("() => Boolean(window.__lpSkipTask)"):
                page.evaluate("() => { window.__lpSkipTask = false; }")
                console.print("[yellow]⏭ Continuing without Google Sign-In.[/yellow]")
                return False
        except Exception:
            pass
    return _has_google_session_cookies(context)


def _wait_for_mail_verification(
    context: Any,
    page: Any,
    target_domain: str,
    auth_email: str,
    imap_password: str,
    task_label: str,
    skip_gated: bool = False,
    wait_seconds: int = 900,
) -> tuple[str, Any]:
    """
    Wait on an email-verification / confirmation screen WITHOUT moving to the next website.
    Monitors:
      1) IMAP inbox (if configured) to automatically open activation link or fill OTP.
      2) New tabs opened in Chrome when user clicks the verification link in Gmail.
      3) Current tab navigation / login transition / email-confirmed text.
      4) Chrome HUD 'Mail Verified — Continue' or 'Skip Site' buttons.
    """
    if skip_gated:
        return ("defer", page)

    dom_clean = str(target_domain or "").lower().removeprefix("www.")
    dom_root = dom_clean.split(".")[0] if dom_clean else ""
    existing_pages = set(getattr(context, "pages", []) or [])
    start_url = page.url
    min_email_ts = time.time() - 30.0
    last_imap_ts = 0.0
    deadline = time.time() + wait_seconds

    console.print(
        f"[bold yellow]⏸ Waiting for email verification on {dom_clean} ({auth_email})[/bold yellow] — "
        "will NOT advance to next website until verified (click verification link in Gmail or click 'Mail Verified — Continue' in HUD)."
    )

    verified_phrases = (
        "email verified",
        "email has been verified",
        "account activated",
        "successfully verified",
        "your account is now active",
        "thank you for verifying",
        "email confirmed",
    )

    while time.time() < deadline:
        rem = max(1, int(deadline - time.time()))
        _update_browser_hud(
            page,
            task_label,
            f"Verify email sent to {auth_email}. Click verify link in Gmail, or click 'Mail Verified' below ({rem}s)",
            color="#f59e0b",
            show_skip=True,
            show_verified_btn=True,
        )
        page.wait_for_timeout(1000)

        # 1. Optional IMAP Inbox polling (freshness + high-confidence domain match enforced)
        if (imap_password or os.environ.get("LP_IMAP_PASSWORD", "").strip()) and (time.time() - last_imap_ts) >= 4.5:
            last_imap_ts = time.time()
            inbox_hit = poll_inbox_for_verification(
                dom_clean,
                email_addr=auth_email,
                imap_password=imap_password,
                min_timestamp=min_email_ts,
            )
            if inbox_hit.get("verify_url"):
                console.print("  [bold green]↳ Activation link found in inbox — opening automatically![/bold green]")
                if _navigate_resilient(page, str(inbox_hit["verify_url"]), ""):
                    page.wait_for_timeout(2000)
                    # Do not blindly assume verified until post-navigation page is inspected
            elif inbox_hit.get("otp_code"):
                if _fill_otp_code_in_page(page, str(inbox_hit["otp_code"])):
                    console.print("  [bold green]↳ Auto-filled verification OTP from inbox; waiting for confirmation...[/bold green]")

        # 2. Detect newly opened same-domain verification tab in Chrome (e.g. clicked link inside Gmail tab!)
        try:
            for p in list(getattr(context, "pages", []) or []):
                if p in existing_pages or p == page:
                    continue
                pu = str(getattr(p, "url", "") or "").lower()
                if not pu or pu.startswith("about:"):
                    continue
                if "mail.google.com" in pu or "accounts.google.com" in pu:
                    continue
                if (dom_clean and dom_clean in pu) or (dom_root and len(dom_root) >= 3 and dom_root in pu):
                    console.print(f"  [bold green]↳ Detected verified activation tab ({p.url}) — resuming automation![/bold green]")
                    try:
                        p.bring_to_front()
                    except Exception:
                        pass
                    p.wait_for_timeout(1800)
                    return ("verified", p)
        except Exception:
            pass

        # 3. Inspect current page & HUD clicks
        try:
            snap = page.evaluate(DOM_EXTRACTION_JS)
        except Exception:
            page.wait_for_timeout(1000)
            continue

        if snap.get("skip_requested"):
            try:
                page.evaluate("() => { window.__lpSkipTask = false; }")
            except Exception:
                pass
            return ("skip", page)

        if snap.get("mail_verified_clicked"):
            try:
                page.evaluate("() => { window.__lpMailVerified = false; }")
            except Exception:
                pass
            console.print("[bold green]✓ Mail Verified clicked — continuing forward![/bold green]")
            return ("verified", page)

        vis_low = str(snap.get("visible_text_sample") or "").lower()
        if any(vp in vis_low for vp in verified_phrases):
            console.print("[bold green]✓ Email verification confirmed on page — continuing forward![/bold green]")
            return ("verified", page)
        if page.url != start_url and not any(tok in vis_low for tok in EMAIL_VERIFICATION_SENT_MARKERS):
            console.print("[bold green]✓ Redirected after mail verification — continuing forward![/bold green]")
            return ("verified", page)
        if is_logged_in_screen(snap, page_url=page.url):
            console.print("[bold green]✓ Logged in after email verification — continuing forward![/bold green]")
            return ("verified", page)

    return ("defer", page)


def _close_extra_tabs(context: Any, main_page: Any, protected_pages: Optional[Set[Any]] = None) -> Any:
    """Return active page while preserving ALL previously opened website tabs (protected_pages)."""
    pages = list(context.pages)
    if not pages:
        return context.new_page()
    keep = main_page if main_page in pages else pages[-1]
    prot = protected_pages or set()
    for p in pages:
        if p != keep and p not in prot:
            pu = str(getattr(p, "url", "") or "").lower()
            # Only clean up stray empty popup windows; keep user/site tabs intact!
            if pu in ("", "about:blank"):
                try:
                    p.close()
                except Exception:
                    pass
    return keep


def _safe_api_update(api: Optional[AgentApiClient], campaign_id: str, task_id: str, **kwargs: Any) -> None:
    if api is None:
        return
    try:
        api.update_task(campaign_id, task_id, **kwargs)
    except Exception:
        pass


def _safe_record_site_playbook(domain_or_url: str, **kwargs: Any) -> None:
    """
    Persist playbook updates safely: if LINKPILOT_MASTER_KEY is unavailable in the local CLI
    environment, skip encrypted credential storage (never store plaintext) and still save
    non-secret route/platform metadata.
    """
    try:
        record_site_playbook(domain_or_url, **kwargs)
    except Exception as exc:
        if "MasterKeyConfigurationError" in type(exc).__name__ or "LINKPILOT_MASTER_KEY" in str(exc):
            safe_kw = {k: v for k, v in kwargs.items() if k not in ("verified_email", "verified_password")}
            try:
                record_site_playbook(domain_or_url, **safe_kw)
            except Exception:
                pass
        else:
            raise


TEACH_OBSERVER_JS = """
() => {
  if (window.__lpTeachInstalled) return;
  window.__lpTeachInstalled = true;
  const KEY = '__lp_teach_events_v1';
  function loadEvents() {
    try {
      return JSON.parse(sessionStorage.getItem(KEY) || '[]') || [];
    } catch (e) {
      return window.__lpTeachEvents || [];
    }
  }
  function saveEvent(ev) {
    const arr = loadEvents();
    arr.push(ev);
    const trimmed = arr.slice(-40);
    window.__lpTeachEvents = trimmed;
    try { sessionStorage.setItem(KEY, JSON.stringify(trimmed)); } catch (e) {}
  }
  function safeSelector(el) {
    if (!el) return '';
    if (el.id && /^[a-zA-Z][a-zA-Z0-9_\\-:.]*$/.test(el.id)) return '#' + el.id;
    const nm = el.getAttribute && el.getAttribute('name');
    if (nm) return el.tagName.toLowerCase() + '[name="' + nm.replace(/"/g, '') + '"]';
    return el.tagName ? el.tagName.toLowerCase() : '';
  }
  function labelFor(el) {
    if (!el) return '';
    if (el.id) {
      const lbl = document.querySelector('label[for="' + el.id.replace(/"/g, '') + '"]');
      if (lbl && lbl.innerText) return lbl.innerText.replace(/\\s+/g, ' ').trim().slice(0, 80);
    }
    const wrap = el.closest && el.closest('label');
    if (wrap && wrap.innerText) return wrap.innerText.replace(/\\s+/g, ' ').trim().slice(0, 80);
    return (el.getAttribute && (el.getAttribute('aria-label') || el.getAttribute('placeholder'))) || '';
  }
  document.addEventListener('click', (e) => {
    const t = e.target && e.target.closest ? e.target.closest('a, button, [role="button"], [role="menuitem"], [role="tab"], [role="option"], input[type="submit"]') : e.target;
    if (!t || t.id === 'lp-agent-hud' || (t.closest && t.closest('#lp-agent-hud'))) return;
    saveEvent({
      kind: 'click',
      tag: (t.tagName || '').toLowerCase(),
      label: ((t.innerText || labelFor(t) || '').replace(/\\s+/g, ' ').trim()).slice(0, 80),
      selector: safeSelector(t),
      href: (t.getAttribute && t.getAttribute('href')) || '',
      url: window.location.href.split('#')[0]
    });
  }, true);
  function recordFieldEvent(t) {
    if (!t || (t.closest && t.closest('#lp-agent-hud'))) return;
    const tag = (t.tagName || '').toLowerCase();
    if (!['input', 'textarea', 'select'].includes(tag) && !t.isContentEditable) return;
    const tp = (t.getAttribute && t.getAttribute('type') || 'text').toLowerCase();
    // Never capture field values or password/hidden fields
    if (tp === 'password' || tp === 'hidden') return;
    saveEvent({
      kind: 'field',
      tag: tag,
      type: tp,
      name: (t.getAttribute && t.getAttribute('name')) || '',
      label: labelFor(t),
      selector: safeSelector(t),
      url: window.location.href.split('#')[0]
    });
  }
  document.addEventListener('change', (e) => recordFieldEvent(e.target), true);
  document.addEventListener('focusout', (e) => recordFieldEvent(e.target), true);
}
"""


def _extract_safe_teach_learning(raw_events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Convert raw non-secret DOM observer events into playbook `nav_steps`,
    `field_hints`, and `profile_or_submit_url`. Never stores field values or passwords.
    """
    nav_steps: List[Dict[str, str]] = []
    seen_nav: Set[tuple] = set()
    field_hints: Dict[str, List[str]] = {}
    profile_or_submit_url = ""

    for ev in (raw_events or []):
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("kind") or "")
        url_clean = str(ev.get("url") or "").split("?")[0][:200]
        if kind == "click":
            lbl = str(ev.get("label") or "").strip()[:80]
            sel = str(ev.get("selector") or "").strip()[:120]
            key = (sel, lbl.lower())
            if (sel or lbl) and key not in seen_nav:
                seen_nav.add(key)
                nav_steps.append({"kind": "click", "label": lbl, "selector": sel, "url": url_clean})
        elif kind == "field":
            tp = str(ev.get("type") or "").lower()
            if tp in ("password", "hidden"):
                continue
            sel = str(ev.get("selector") or "").strip()[:120]
            lbl = str(ev.get("label") or "").strip()[:80]
            nm = str(ev.get("name") or "").strip().lower()
            desc = f"{tp} {nm} {lbl.lower()}"
            if any(k in desc for k in ("otp", "code", "token", "2fa")):
                continue
            purpose = ""
            if tp == "url" or any(k in desc for k in ("website", "homepage", "site_url", "web_url", "blog")):
                purpose = "project_url"
            elif tp == "email" or "email" in desc:
                purpose = "email"
            elif "user" in desc:
                purpose = "username"
            elif any(k in desc for k in ("bio", "about", "summary", "tagline")):
                purpose = "short_bio"
            elif any(k in desc for k in ("description", "content", "body", "message")):
                purpose = "description"
            elif any(k in desc for k in ("title", "headline", "subject")):
                purpose = "title"
            elif any(k in desc for k in ("company", "brand", "name")):
                purpose = "brand_name"
            if purpose and sel:
                hints = field_hints.setdefault(purpose, [])
                if lbl and f"label:{lbl}" not in hints:
                    hints.append(f"label:{lbl}")
                if sel not in hints:
                    hints.append(sel)
            if url_clean and not any(k in url_clean.lower() for k in ("/login", "/signin", "/register", "/signup")):
                profile_or_submit_url = url_clean

    return {
        "nav_steps": nav_steps[:10],
        "field_hints": field_hints,
        "profile_or_submit_url": profile_or_submit_url,
    }


def _pause_for_teach_mode(
    context: Any,
    page: Any,
    task_label: str,
    reason: str,
    domain_name: str,
    platform_family: str,
    last_auth_url: str,
    blocked_selectors: Optional[List[str]] = None,
    playbook_path: str = DEFAULT_PLAYBOOK_PATH,
    wait_seconds: int = 900,
) -> tuple[str, Any]:
    """
    Strict single-site pause for `--teach` mode: never auto-advances to the next URL.
    Observes user's manual Chrome clicks & non-secret field mappings and saves them
    to `site_playbooks.py` when the user clicks 'Agent Resume' or 'Done & Next'.
    """
    hint_reason = reason
    if "consent" in reason.lower() or "terms" in reason.lower():
        hint_reason = "Tick Terms/Consent checkbox in Chrome, then click Submit or ▶ Agent Resume"
    console.print(
        f"[bold cyan]🎓 TEACH MODE PAUSE ({domain_name}):[/bold cyan] {hint_reason}\n"
        "   Perform the step manually in Chrome, then click [bold]'▶ Agent Resume'[/bold] "
        "(to let agent continue) or [bold]'✓ Done & Next'[/bold] (when this site is finished)."
    )
    accumulated_events: List[Dict[str, Any]] = []
    seen_event_keys: Set[str] = set()
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if page.is_closed():
            if context.pages:
                page = context.pages[-1]
            else:
                return ("skip", page)
        try:
            page.evaluate(TEACH_OBSERVER_JS)
        except Exception:
            pass
        rem = max(1, int(deadline - time.time()))
        _update_browser_hud(
            page,
            f"TEACH MODE • {task_label}",
            f"{hint_reason[:95]} ({rem}s)",
            color="#0284c7",
            show_skip=True,
            show_teach=True,
        )
        try:
            page.wait_for_timeout(900)
        except Exception:
            continue
        try:
            state = page.evaluate(
                """() => ({
                  teach: window.__lpTeachAction || '',
                  skip: Boolean(window.__lpSkipTask),
                  events: JSON.parse(sessionStorage.getItem('__lp_teach_events_v1') || '[]') || []
                })"""
            )
        except Exception:
            continue

        for ev in (state.get("events") or []):
            if not isinstance(ev, dict):
                continue
            ekey = f"{ev.get('kind')}|{ev.get('selector')}|{ev.get('label')}|{ev.get('url')}"
            if ekey not in seen_event_keys:
                seen_event_keys.add(ekey)
                accumulated_events.append(ev)

        if state.get("skip"):
            try:
                page.evaluate("() => { window.__lpSkipTask = false; }")
            except Exception:
                pass
            return ("skip", page)

        teach_act = str(state.get("teach") or "")
        if teach_act in ("resume", "done"):
            try:
                page.evaluate("() => { window.__lpTeachAction = ''; sessionStorage.removeItem('__lp_teach_events_v1'); }")
            except Exception:
                pass
            learned = _extract_safe_teach_learning(accumulated_events)
            if learned["nav_steps"] or learned["field_hints"] or learned["profile_or_submit_url"] or blocked_selectors:
                _safe_record_site_playbook(
                    domain_name,
                    platform_family=platform_family,
                    auth_url=last_auth_url or None,
                    profile_or_submit_url=learned["profile_or_submit_url"] or (page.url if teach_act == "done" else None),
                    field_hints=learned["field_hints"] or None,
                    nav_steps=learned["nav_steps"] or None,
                    blocked_selectors=blocked_selectors or None,
                    last_status="SUBMITTED" if teach_act == "done" else None,
                    succeeded=(teach_act == "done"),
                    playbook_path=playbook_path,
                )
                console.print(
                    f"  [bold green]↳ Learned from manual steps:[/bold green] "
                    f"{len(learned['nav_steps'])} click(s), {len(learned['field_hints'])} field hint(s) saved to playbook!"
                )
            return (teach_act, page)
    return ("skip", page)


def _execute_single_task_playwright(
    context: Any,
    page: Any,
    api: Optional[AgentApiClient],
    campaign_id: str,
    task: Dict[str, Any],
    project_kit: Dict[str, Any],
    interactive: bool = False,
    skip_gated: bool = False,
    confirm_before_submit: bool = False,
    imap_password: str = "",
    prefer_google_oauth: bool = False,
    playbook_path: str = DEFAULT_PLAYBOOK_PATH,
    teach_mode: bool = False,
) -> Any:
    pre_task_pages = set(getattr(context, "pages", []) or [])
    task_id = task["task_id"]
    target_url = str(task.get("target_url") or "")
    sub_type = str(task.get("submission_type") or "Profile Creation")
    action_url = str(task.get("action_url") or target_url)
    domain_name = str(task.get("domain_name") or target_url)

    if target_url:
        upgraded = detect_submission_opportunity(target_url, fetch_live=False)
        if upgraded.get("primary_type") and upgraded["primary_type"] != "Editorial / Outreach Only":
            sub_type = str(upgraded["primary_type"])
            action_url = str(upgraded.get("action_url") or target_url)

    playbook = get_site_playbook(domain_name, playbook_path=playbook_path)
    if is_playbook_stale(playbook):
        playbook = {k: v for k, v in playbook.items() if k not in ("auth_url", "profile_or_submit_url")}
    effective_kit = dict(project_kit or {})
    auth_email = str(effective_kit.get("contact_email") or "").strip()
    saved_pwd = get_verified_password(domain_name, auth_email, playbook_path=playbook_path)
    if saved_pwd and not effective_kit.get("_explicit_password_override"):
        effective_kit["signup_password"] = saved_pwd
    # If homepage only, jump straight to learned winning auth_url when available
    if playbook.get("auth_url") and urlsplit(action_url).path in ("", "/"):
        action_url = str(playbook["auth_url"])

    if any(ro in target_url.lower() for ro in ("acrobat.adobe.com/id/", "drive.google.com/file/", "dropbox.com/s/")):
        _safe_api_update(
            api, campaign_id, task_id,
            status="SKIPPED",
            notes="Read-only shared file viewer link (no public backlink submission)",
            log_line="Auto-skipped read-only viewer URL",
        )
        console.print(f"[dim]⏭ Skipped read-only viewer URL: {target_url}[/dim]")
        return page

    task_label = f"Task #{task.get('order_index')} • {domain_name}"
    console.print(
        f"\n[bold cyan]▶ {task_label}[/bold cyan] — [bold]{action_url}[/bold] ([magenta]{sub_type}[/magenta] | DA {task.get('lp_da_display')})"
    )

    nav_ok, nav_status = _navigate_resilient_with_status(page, action_url, target_url)
    if not nav_ok:
        _safe_api_update(
            api, campaign_id, task_id,
            status="FAILED",
            notes=f"Site unreachable or timed out ({action_url})",
            log_line=f"Navigation timed out on {action_url}",
        )
        console.print(f"[red]✗ Timed out loading {action_url} — moving to next URL[/red]")
        return page

    if nav_status in (403, 429):
        reason_code = "RATE_LIMITED (HTTP 429)" if nav_status == 429 else "ACCESS_DENIED (HTTP 403)"
        _safe_api_update(
            api, campaign_id, task_id,
            status="NEEDS_USER_ACTION",
            submitted_backlink_url=page.url,
            notes=f"Stopped: {reason_code} — automated retries halted",
            log_line=f"Halted on {reason_code}",
        )
        console.print(f"[yellow]⏭ Stopped #{task.get('order_index')} ({reason_code}) -> next URL[/yellow]")
        return _close_extra_tabs(context, page, pre_task_pages)

    clicked_signatures: Set[str] = set()
    tried_probe_origins: Set[str] = set()
    tried_post_origins: Set[str] = set()
    submitted_form_attempts: Dict[str, int] = {}
    username_attempt = 0
    form_advanced_after_submit = False
    authenticated_ok = False
    unverified_auth_transition = False
    placed_project_url = False
    last_validation_err = ""
    pending_auth_switch = ""
    switched_auth_count = 0
    captcha_gate_hits = 0
    platform_family = str(playbook.get("platform_family") or "generic")
    last_auth_url = ""
    last_backlink_url = ""
    oauth_opener_page = None
    failed_selectors_this_task: List[str] = []
    discovered_strategy: Optional[Dict[str, Any]] = None

    step_num = 0
    max_steps = 28 if teach_mode else 16
    while step_num < max_steps:
        step_num += 1
        if page.is_closed():
            if oauth_opener_page is not None and not oauth_opener_page.is_closed():
                page = oauth_opener_page
                oauth_opener_page = None
            elif context.pages:
                page = context.pages[-1]
            else:
                page = context.new_page()
            try:
                page.bring_to_front()
                page.wait_for_timeout(1500)
            except Exception:
                pass
        try:
            page.evaluate(COOKIE_DISMISS_JS)
        except Exception:
            pass

        _update_browser_hud(page, task_label, f"Step {step_num}/16 ({sub_type}) — Checking auth & forms...")
        snapshot = _wait_for_spa_hydration(page, max_wait_ms=3800 if step_num <= 2 else 2200)
        if page.is_closed():
            if oauth_opener_page is not None and not oauth_opener_page.is_closed():
                page = oauth_opener_page
                oauth_opener_page = None
            elif context.pages:
                page = context.pages[-1]
            try:
                page.bring_to_front()
                page.wait_for_timeout(1500)
            except Exception:
                pass
            continue
        if step_num == 1:
            cls_detail = classify_auth_screen_detailed(snapshot, page_url=page.url, http_status=nav_status)
            if cls_detail["tier"] == "medium" and not cls_detail["requires_human"]:
                snapshot = _wait_for_spa_hydration(page, max_wait_ms=1400)
            discovered_strategy = discover_live_backlink_type(snapshot, page_url=page.url, initial_type=sub_type)
            req_check = analyze_backlink_requirements(discovered_strategy["backlink_type"], effective_kit)
            if sub_type == "Editorial / Outreach Only" and discovered_strategy["planner_type"] != "Editorial / Outreach Only":
                sub_type = discovered_strategy["planner_type"]
            req_status = "OK" if req_check["ready"] else f"Missing: {', '.join(req_check['missing_requirements'])}"
            console.print(
                f"  [dim]↳ Backlink Type:[/dim] [bold]{discovered_strategy['backlink_type']}[/bold] "
                f"({int(discovered_strategy['confidence'] * 100)}%) | "
                f"[dim]Process:[/dim] {req_check['process_summary']} | [dim]Req:[/dim] {req_status}"
            )
        title_now = snapshot.get("page_title") or ""
        val_errors = snapshot.get("validation_errors") or []
        vis_low = str(snapshot.get("visible_text_sample") or "").lower()
        err_blob = (" ".join(val_errors) + " " + vis_low[:1200]).lower()

        if val_errors and "accounts.google.com" not in (page.url or "").lower():
            last_validation_err = val_errors[0]

        # Detect email verification link sent screen (even if Resend/Change-Email inputs are present)
        if form_advanced_after_submit and classify_auth_screen(snapshot, page_url=page.url, http_status=nav_status) == "EMAIL_VERIFICATION":
            email_used = effective_kit.get("contact_email") or "campaign email"
            _safe_api_update(
                api, campaign_id, task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=f"Waiting for email verification link ({email_used})",
                log_line=f"Signup succeeded; waiting for email verification ({email_used})",
            )
            mv_outcome, page = _wait_for_mail_verification(
                context=context,
                page=page,
                target_domain=domain_name,
                auth_email=email_used,
                imap_password=imap_password,
                task_label=task_label,
                skip_gated=skip_gated,
            )
            if mv_outcome == "verified":
                submitted_form_attempts.clear()
                form_advanced_after_submit = True
                # If still sitting on static 'check your email' screen after manual confirm, jump to login/root to continue!
                try:
                    post_mv_snap = _wait_for_spa_hydration(page, max_wait_ms=1800)
                    post_mv_vis = str(post_mv_snap.get("visible_text_sample") or "").lower()
                    if any(tok in post_mv_vis for tok in EMAIL_VERIFICATION_SENT_MARKERS) and not (post_mv_snap.get("fields") or []) and not is_logged_in_screen(post_mv_snap, page.url):
                        login_dest = last_auth_url or f"https://{domain_name}/login"
                        _navigate_resilient(page, login_dest, f"https://{domain_name}/")
                except Exception:
                    pass
                continue
            if mv_outcome == "skip":
                _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped during mail verification", log_line="Skipped by user")
                return _close_extra_tabs(context, page, pre_task_pages)
            _update_browser_hud(page, task_label, f"✓ Signed up! Verify link sent to {email_used}", color="#16a34a")
            console.print(f"[bold green]✓ SIGNED UP (Verify Inbox):[/bold green] Confirmation sent to {email_used}")
            return _close_extra_tabs(context, page, pre_task_pages)

        allow_oauth_consent = bool(prefer_google_oauth and effective_kit.get("permit_google_oauth", True))
        expected_project_email = str(effective_kit.get("contact_email") or "").strip()
        gate = detect_human_verification_gate(
            "",
            page.url,
            title_now,
            dom_snapshot=snapshot,
            allow_oauth_consent=allow_oauth_consent,
            expected_email=expected_project_email,
        )
        defer_inline_captcha_until_filled = False
        if gate["gated"] and gate.get("gate_type") == "CAPTCHA":
            pre_plan = plan_form_actions(
                snapshot,
                project_kit=effective_kit,
                submission_type=sub_type,
                already_registered=authenticated_ok or form_advanced_after_submit,
                clicked_signatures=clicked_signatures,
                username_attempt=username_attempt,
                page_url=page.url,
                force_auth_switch=pending_auth_switch,
                prefer_google_oauth=prefer_google_oauth,
            )
            if pre_plan.get("mode") == "FILL_AND_SUBMIT" and any(
                f.get("action") != "noop_already_filled" for f in (pre_plan.get("fills") or [])
            ):
                defer_inline_captcha_until_filled = True

        if gate["gated"] and not defer_inline_captcha_until_filled:
            if gate.get("gate_type") == "CAPTCHA":
                captcha_gate_hits += 1
                if captcha_gate_hits > 2:
                    msg = f"Form rejected / CAPTCHA kept resetting after {captcha_gate_hits - 1} attempts"
                    if teach_mode:
                        t_act, page = _pause_for_teach_mode(
                            context, page, task_label, msg,
                            domain_name, platform_family, last_auth_url, failed_selectors_this_task, playbook_path=playbook_path,
                        )
                        if t_act == "resume":
                            captcha_gate_hits = 0
                            playbook = get_site_playbook(domain_name, playbook_path=playbook_path)
                            submitted_form_attempts.clear()
                            continue
                        if t_act == "done":
                            _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Completed in Teach Mode", log_line=f"Teach mode completed on {page.url}")
                            return _close_extra_tabs(context, page, pre_task_pages)
                        _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped in Teach Mode", log_line="Skipped by user in Teach Mode")
                        return _close_extra_tabs(context, page, pre_task_pages)
                    _safe_api_update(api, campaign_id, task_id, status="NEEDS_USER_ACTION", submitted_backlink_url=page.url, notes=msg, log_line=msg)
                    console.print(f"[yellow]⏭ Stopped #{task.get('order_index')} ({msg}) -> next URL[/yellow]")
                    return _close_extra_tabs(context, page, pre_task_pages)
            _safe_api_update(
                api, campaign_id, task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=gate["reason"],
                log_line=f"Step {step_num}: {gate['reason']}",
            )
            outcome = _wait_or_prompt_on_gate(
                page,
                gate,
                task_label,
                interactive=interactive,
                skip_gated=skip_gated,
                target_domain=domain_name,
                auth_email=auth_email,
                imap_password=imap_password,
            )
            record_auth_attempt(
                domain_name,
                gate.get("gate_type") or "GATE",
                outcome.upper(),
                human_handoff=True,
                recovered=(outcome == "cleared"),
                playbook_path=playbook_path,
            )
            if outcome == "defer":
                console.print(f"[yellow]⏭ Deferred #{task.get('order_index')} ({gate['reason']}) -> advancing to next URL[/yellow]")
                return _close_extra_tabs(context, page, pre_task_pages)
            if outcome == "skip":
                _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped at verification gate", log_line="Skipped by user")
                return _close_extra_tabs(context, page, pre_task_pages)
            if outcome == "done":
                _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Submitted manually", log_line="Marked submitted by user")
                return _close_extra_tabs(context, page, pre_task_pages)
            # Manual gate was completed: reset form retry counters only on first clearance to avoid infinite CAPTCHA loops
            if captcha_gate_hits <= 1:
                submitted_form_attempts.clear()
            nav_status = 200
            if gate.get("gate_type") in ("OTP_OR_EMAIL_VERIFY", "SSO_LOGIN_WALL") or submitted_form_attempts:
                form_advanced_after_submit = True
            snapshot = _wait_for_spa_hydration(page, max_wait_ms=2200)
            title_now = snapshot.get("page_title") or ""
            vis_low = str(snapshot.get("visible_text_sample") or "").lower()

        detected_fam = detect_platform_family(snapshot, page_url=page.url)
        if detected_fam != "generic":
            platform_family = detected_fam

        # Track whether user is now authenticated ONLY with multi-signal evidence
        if is_logged_in_screen(snapshot, page_url=page.url):
            if not authenticated_ok:
                authenticated_ok = True
                console.print(f"  [bold green]↳ Step {step_num}: Auth Succeeded (Logged In | {platform_family})[/bold green] on {page.url}")
                _safe_record_site_playbook(
                    domain_name,
                    platform_family=platform_family,
                    auth_url=last_auth_url or None,
                    verified_email=auth_email,
                    verified_password=str(effective_kit.get("signup_password") or ""),
                    playbook_path=playbook_path,
                )
            try:
                if _verify_live_backlink_in_html(page.content(), effective_kit, page_url=page.url):
                    _update_browser_hud(page, task_label, "✓ Live backlink verified!", color="#22c55e")
                    _safe_api_update(
                        api, campaign_id, task_id,
                        status="LIVE_VERIFIED",
                        submitted_backlink_url=page.url,
                        notes=f"Live backlink verified on {page.url}",
                        log_line=f"Verified live link to {effective_kit.get('project_url')} on {page.url}",
                    )
                    record_site_playbook(
                        domain_name,
                        platform_family=platform_family,
                        auth_url=last_auth_url or None,
                        profile_or_submit_url=last_backlink_url or page.url,
                        last_status="LIVE_VERIFIED",
                        succeeded=True,
                        playbook_path=playbook_path,
                    )
                    console.print(f"[bold green]✓ LIVE VERIFIED:[/bold green] {page.url}")
                    return _close_extra_tabs(context, page, pre_task_pages)
            except Exception:
                pass

        plan = plan_form_actions(
            snapshot,
            project_kit=effective_kit,
            submission_type=sub_type,
            already_registered=authenticated_ok or form_advanced_after_submit,
            clicked_signatures=clicked_signatures,
            username_attempt=username_attempt,
            page_url=page.url,
            force_auth_switch=pending_auth_switch,
            prefer_google_oauth=prefer_google_oauth,
            http_status=nav_status,
            learned_playbook=playbook,
            backlink_strategy=discovered_strategy,
        )
        pending_auth_switch = ""
        mode = plan.get("mode")
        auth_screen = plan.get("auth_screen") or "LANDING"
        if auth_screen in ("LOGIN", "SIGNUP", "AUTH_EMAIL_STEP"):
            last_auth_url = page.url

        allow_check = validate_planned_action(plan, page.url, allow_oauth=allow_oauth_consent)
        if not allow_check["valid"]:
            _safe_api_update(
                api, campaign_id, task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=f"Blocked unsafe planner action: {allow_check['reason']}",
                log_line=f"Blocked action ({allow_check['reason']})",
            )
            return _close_extra_tabs(context, page, pre_task_pages)

        if mode in ("STOP_AUTH_STATE", "NEEDS_USER_CONSENT", "NEEDS_USER_REVIEW", "NEEDS_USER_CREDENTIALS"):
            if teach_mode:
                t_act, page = _pause_for_teach_mode(
                    context, page, task_label, plan.get("reason") or f"Paused at {auth_screen}",
                    domain_name, platform_family, last_auth_url, failed_selectors_this_task, playbook_path=playbook_path,
                )
                if t_act == "resume":
                    playbook = get_site_playbook(domain_name, playbook_path=playbook_path)
                    submitted_form_attempts.clear()
                    continue
                if t_act == "done":
                    _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Completed in Teach Mode", log_line=f"Teach mode completed on {page.url}")
                    return _close_extra_tabs(context, page, pre_task_pages)
                _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped in Teach Mode", log_line="Skipped by user in Teach Mode")
                return _close_extra_tabs(context, page, pre_task_pages)
            _safe_api_update(
                api, campaign_id, task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=plan.get("reason") or f"Paused at {auth_screen}",
                log_line=f"Paused ({mode}): {plan.get('reason') or auth_screen}",
            )
            console.print(f"[yellow]⏭ #{task.get('order_index')} paused ({mode}: {plan.get('reason')}) -> advancing[/yellow]")
            return _close_extra_tabs(context, page, pre_task_pages)

        if mode == "NEEDS_USER_FILE":
            if teach_mode:
                t_act, page = _pause_for_teach_mode(
                    context, page, task_label, plan.get("reason") or "Media upload required",
                    domain_name, platform_family, last_auth_url, failed_selectors_this_task, playbook_path=playbook_path,
                )
                if t_act == "resume":
                    playbook = get_site_playbook(domain_name, playbook_path=playbook_path)
                    submitted_form_attempts.clear()
                    continue
                if t_act == "done":
                    _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Completed in Teach Mode", log_line=f"Teach mode completed on {page.url}")
                    return _close_extra_tabs(context, page, pre_task_pages)
                _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped in Teach Mode", log_line="Skipped by user in Teach Mode")
                return _close_extra_tabs(context, page, pre_task_pages)
            _safe_api_update(
                api, campaign_id, task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=plan["reason"],
                log_line=plan["reason"],
            )
            console.print(f"[yellow]⏭ #{task.get('order_index')} requires media file upload — advancing[/yellow]")
            return _close_extra_tabs(context, page, pre_task_pages)

        if mode in ("CLICK_LINK", "CLICK_ELEMENT"):
            target_info = plan.get("target") or {}
            sig = target_info.get("sig") or f"sel:{plan.get('nav_selector')}"
            clicked_signatures.add(sig)
            label_desc = target_info.get("label") or plan.get("nav_href") or "CTA"
            _update_browser_hud(page, task_label, f"Step {step_num} [{auth_screen}]: Clicking '{label_desc}'...")
            _safe_api_update(api, campaign_id, task_id, status="RUNNING", log_line=f"Step {step_num} [{auth_screen}]: Clicking '{label_desc}'")
            console.print(f"  [cyan]↳ Step {step_num} [{auth_screen}]:[/cyan] Clicking [bold]{label_desc}[/bold]")

            prev_pages_len = len(context.pages)
            clicked_ok = False
            nav_sel = plan.get("nav_selector")
            nav_href = plan.get("nav_href")
            if nav_sel:
                try:
                    _highlight_element(page, nav_sel)
                    loc = page.locator(nav_sel).first
                    loc.scroll_into_view_if_needed(timeout=2000)
                    loc.click(timeout=4500)
                    clicked_ok = True
                except Exception:
                    try:
                        page.locator(nav_sel).first.click(force=True, timeout=2500)
                        clicked_ok = True
                    except Exception:
                        clicked_ok = False
            if not clicked_ok and nav_href:
                abs_target = urljoin(page.url, nav_href)
                clicked_ok = _navigate_resilient(page, abs_target, "")
            if clicked_ok:
                try:
                    page.wait_for_timeout(3000 if "GOOGLE_OAUTH" in auth_screen else 2000)
                except Exception:
                    # Popup windows (e.g. Google OAuth consent) often self-close right after click
                    pass
                if page.is_closed():
                    if oauth_opener_page is not None and not oauth_opener_page.is_closed():
                        page = oauth_opener_page
                        oauth_opener_page = None
                    elif context.pages:
                        page = context.pages[-1]
                    try:
                        page.bring_to_front()
                        page.wait_for_timeout(2200)
                    except Exception:
                        pass
                elif len(context.pages) > prev_pages_len:
                    oauth_opener_page = page
                    page = context.pages[-1]
                    try:
                        page.bring_to_front()
                        page.wait_for_timeout(1500)
                    except Exception:
                        pass
                if not page.is_closed() and "#google_vignette" in page.url and nav_href:
                    # Google Vignette ad overlay intercepted the click — dismiss & open real href directly
                    try:
                        page.keyboard.press("Escape")
                        page.wait_for_timeout(500)
                    except Exception:
                        pass
                    _navigate_resilient(page, urljoin(page.url.split("#")[0], nav_href), "")
                continue
            if nav_sel:
                failed_selectors_this_task.append(nav_sel)
            break

        if mode == "FILL_AND_SUBMIT":
            fp_key = f"{page.url.split('?')[0]}::{auth_screen}::{plan.get('form_fingerprint', '')}"
            prev_tries = submitted_form_attempts.get(fp_key, 0)

            if prev_tries >= 1:
                if prev_tries == 1 and switched_auth_count == 0 and any(w in err_blob for w in SIGNUP_TO_LOGIN_ERROR_MARKERS):
                    console.print(f"  [yellow]↳ Email already registered — auto-switching from Signup to Login![/yellow]")
                    pending_auth_switch = "TO_LOGIN"
                    switched_auth_count += 1
                    continue
                if prev_tries == 1 and switched_auth_count == 0 and any(w in err_blob for w in LOGIN_TO_SIGNUP_ERROR_MARKERS):
                    console.print(f"  [yellow]↳ Account not found on Login — auto-switching to Sign Up![/yellow]")
                    pending_auth_switch = "TO_SIGNUP"
                    switched_auth_count += 1
                    continue
                if prev_tries == 1 and any(w in last_validation_err.lower() for w in ("taken", "already in use", "unavailable", "username")):
                    username_attempt += 1
                else:
                    reason_msg = f"{auth_screen} rejected: {last_validation_err}" if last_validation_err else f"{auth_screen} form stayed on page (invalid credentials, hidden captcha, or manual verification required)"
                    if teach_mode:
                        t_act, page = _pause_for_teach_mode(
                            context, page, task_label, reason_msg,
                            domain_name, platform_family, last_auth_url, failed_selectors_this_task, playbook_path=playbook_path,
                        )
                        if t_act == "resume":
                            playbook = get_site_playbook(domain_name, playbook_path=playbook_path)
                            submitted_form_attempts.clear()
                            continue
                        if t_act == "done":
                            _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Completed in Teach Mode", log_line=f"Teach mode completed on {page.url}")
                            return _close_extra_tabs(context, page, pre_task_pages)
                        _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped in Teach Mode", log_line="Skipped by user in Teach Mode")
                        return _close_extra_tabs(context, page, pre_task_pages)
                    _safe_api_update(
                        api, campaign_id, task_id,
                        status="NEEDS_USER_ACTION",
                        submitted_backlink_url=page.url,
                        notes=reason_msg,
                        log_line=f"Stopped repeating {auth_screen} form on {page.url}: {reason_msg}",
                    )
                    console.print(f"[yellow]⏭ Stopped {auth_screen} form #{task.get('order_index')} ({reason_msg[:85]}) -> next URL[/yellow]")
                    return _close_extra_tabs(context, page, pre_task_pages)

            submitted_form_attempts[fp_key] = prev_tries + 1
            filled_purposes = []
            last_filled_sel = ""

            had_select_action = False
            handled_select_selectors: Set[str] = set()
            for item in plan["fills"]:
                sel = item["selector"]
                act = item["action"]
                val = item["value"]
                purpose = item["purpose"]
                if act == "noop_already_filled":
                    filled_purposes.append(purpose)
                    continue
                _update_browser_hud(page, task_label, f"Step {step_num} [{auth_screen}]: Filling {purpose}...")
                try:
                    if act in ("fill", "fill_date", "fill_rich"):
                        if _fill_field_atomic(page, sel, val, action_type=act):
                            filled_purposes.append(purpose)
                            last_filled_sel = sel
                    elif act == "select":
                        _highlight_element(page, sel)
                        page.locator(sel).first.select_option(val, timeout=3500)
                        filled_purposes.append(purpose)
                        handled_select_selectors.add(sel)
                        had_select_action = True
                    elif act == "select_combobox":
                        _highlight_element(page, sel)
                        loc = page.locator(sel).first
                        loc.click(timeout=3000)
                        page.wait_for_timeout(300)
                        opt_loc = page.locator(f'[role="option"]:has-text("{val}")').first
                        opt_loc.click(timeout=3000)
                        filled_purposes.append(purpose)
                        had_select_action = True
                    elif act == "check":
                        _highlight_element(page, sel)
                        loc = page.locator(sel).first
                        try:
                            loc.check(timeout=3000)
                        except Exception:
                            loc.click(timeout=3000)
                        filled_purposes.append(purpose)
                    elif act == "upload":
                        page.locator(sel).first.set_input_files(val, timeout=5000)
                        filled_purposes.append(purpose)
                    proj_dom = str(effective_kit.get("domain_name") or "").lower().strip()
                    if purpose == "project_url" or (
                        purpose in ("short_bio", "description")
                        and proj_dom
                        and proj_dom in str(val).lower()
                    ):
                        placed_project_url = True
                        last_backlink_url = page.url
                except Exception:
                    continue

            # Handle cascading AJAX dropdowns (e.g. Category -> Subcategory, Country -> State -> City) before submit!
            if had_select_action:
                for _ in range(2):
                    page.wait_for_timeout(700)
                    try:
                        dyn_snap = page.evaluate(DOM_EXTRACTION_JS)
                    except Exception:
                        break
                    newly_selected = False
                    cat_t = str(effective_kit.get("category") or "Business")
                    kws_t = list(effective_kit.get("anchor_keywords") or [])
                    for f in (dyn_snap.get("fields") or []):
                        if str(f.get("tag") or "").lower() != "select":
                            continue
                        fsel = str(f.get("selector") or "").strip()
                        if not fsel or fsel in handled_select_selectors or str(f.get("current_value") or "").strip():
                            continue
                        opt_val = _match_select_option(f.get("options") or [], cat_t, kws_t)
                        if opt_val:
                            try:
                                _highlight_element(page, fsel)
                                page.locator(fsel).first.select_option(opt_val, timeout=3000)
                                handled_select_selectors.add(fsel)
                                filled_purposes.append("select_field")
                                newly_selected = True
                            except Exception:
                                pass
                    if not newly_selected:
                        break

            if not filled_purposes:
                if teach_mode:
                    t_act, page = _pause_for_teach_mode(
                        context, page, task_label,
                        f"Could not fill form fields on {page.url}",
                        domain_name, platform_family, last_auth_url, failed_selectors_this_task, playbook_path=playbook_path,
                    )
                    if t_act == "resume":
                        playbook = get_site_playbook(domain_name, playbook_path=playbook_path)
                        submitted_form_attempts.clear()
                        continue
                    if t_act == "done":
                        _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Completed in Teach Mode", log_line=f"Teach mode completed on {page.url}")
                        return _close_extra_tabs(context, page, pre_task_pages)
                    _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped in Teach Mode", log_line="Skipped by user in Teach Mode")
                    return _close_extra_tabs(context, page, pre_task_pages)
                break

            console.print(f"  [green]↳ Step {step_num} [{auth_screen}]:[/green] Filled [bold]{', '.join(filled_purposes)}[/bold]")
            _safe_api_update(
                api, campaign_id, task_id,
                status="RUNNING",
                log_line=f"Step {step_num} [{auth_screen}]: Filled {', '.join(filled_purposes)}",
            )

            # If this form had an inline CAPTCHA, we filled all inputs FIRST -> now pause for user to solve CAPTCHA before clicking Submit!
            if defer_inline_captcha_until_filled:
                captcha_gate_hits += 1
                if captcha_gate_hits > 2:
                    msg = f"Form stayed on page after {captcha_gate_hits - 1} CAPTCHA attempts"
                    _safe_api_update(api, campaign_id, task_id, status="NEEDS_USER_ACTION", submitted_backlink_url=page.url, notes=msg, log_line=msg)
                    console.print(f"[yellow]⏭ Stopped #{task.get('order_index')} ({msg}) -> next URL[/yellow]")
                    return _close_extra_tabs(context, page, pre_task_pages)
                outcome = _wait_or_prompt_on_gate(
                    page,
                    {**gate, "reason": f"Form filled! Complete {gate['reason']} in Chrome to auto-submit"},
                    task_label,
                    interactive=interactive,
                    skip_gated=skip_gated,
                    target_domain=domain_name,
                    auth_email=auth_email,
                    imap_password=imap_password,
                )
                if outcome == "defer":
                    console.print(f"[yellow]⏭ Deferred #{task.get('order_index')} ({gate['reason']}) -> advancing to next URL[/yellow]")
                    return _close_extra_tabs(context, page, pre_task_pages)
                if outcome == "skip":
                    _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped at verification gate", log_line="Skipped by user")
                    return _close_extra_tabs(context, page, pre_task_pages)
                if outcome == "done":
                    _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Submitted manually", log_line="Marked submitted by user")
                    return _close_extra_tabs(context, page, pre_task_pages)

            if confirm_before_submit and sys.stdin.isatty():
                ans = input("Submit pre-filled form? ([Enter]=yes / s=skip): ").strip().lower()
                if ans in ("s", "skip"):
                    _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped before submit", log_line="Skipped by user")
                    return _close_extra_tabs(context, page, pre_task_pages)

            url_before = page.url
            sub_sel = plan.get("submit_selector")
            clicked_submit = False
            if sub_sel:
                try:
                    _highlight_element(page, sub_sel)
                    _update_browser_hud(page, task_label, f"Step {step_num} [{auth_screen}]: Submitting...")
                    page.locator(sub_sel).first.click(timeout=5500)
                    clicked_submit = True
                except Exception:
                    clicked_submit = False
            if not clicked_submit and last_filled_sel:
                try:
                    page.locator(last_filled_sel).first.press("Enter", timeout=3000)
                    clicked_submit = True
                except Exception:
                    pass

            page.wait_for_timeout(2800)

            after_snap = _wait_for_spa_hydration(page, max_wait_ms=2400)
            after_fp = "|".join(sorted(f["selector"] for f in (after_snap.get("fields") or [])))
            after_vis_low = str(after_snap.get("visible_text_sample") or "").lower()
            after_errs = after_snap.get("validation_errors") or []
            if after_errs:
                last_validation_err = after_errs[0]
            after_err_blob = (" ".join(after_errs) + " " + after_vis_low[:1200]).lower()

            url_changed = page.url.split("#google_vignette")[0] != url_before.split("#google_vignette")[0]
            has_success_banner = any(phr in after_vis_low for phr in SUBMISSION_SUCCESS_PHRASES)
            same_form_still_stuck = (not url_changed) and (after_fp == plan.get("form_fingerprint", "")) and not has_success_banner

            # Check immediate failure classification, smart error-to-action recovery & Signup <-> Login switch!
            err_action = analyze_page_error_and_action(after_err_blob, auth_screen=auth_screen, http_status=nav_status)
            act_code = err_action["action"]
            if has_success_banner and act_code in ("PAUSE_REQUIRED_FIELD", "NONE"):
                act_code = "NONE"
            if act_code in ("PAUSE_RATE_LIMIT", "PAUSE_ACCESS_DENIED", "PAUSE_LOCKED", "PAUSE_PASSWORD_POLICY", "PAUSE_REQUIRED_FIELD", "PAUSE_CAPTCHA"):
                _safe_api_update(
                    api, campaign_id, task_id,
                    status="NEEDS_USER_ACTION",
                    submitted_backlink_url=page.url,
                    notes=f"{err_action['reason']}: {last_validation_err}" if last_validation_err else err_action["reason"],
                    log_line=f"Halted ({act_code}): {err_action['reason']}",
                )
                console.print(f"[yellow]⏭ Stopped #{task.get('order_index')} ({act_code}: {err_action['reason']}) -> next URL[/yellow]")
                return _close_extra_tabs(context, page, pre_task_pages)

            if act_code == "RETRY_NEW_USERNAME" and username_attempt < 3:
                username_attempt += 1
                submitted_form_attempts.pop(fp_key, None)
                console.print(f"  [yellow]↳ Username taken — retrying with alternate handle (#{username_attempt})![/yellow]")
                continue

            if act_code == "RETRY_URL_FORMAT" and effective_kit.get("project_url"):
                raw_pu = str(effective_kit["project_url"]).strip()
                if not raw_pu.startswith(("http://", "https://")):
                    effective_kit["project_url"] = f"https://{raw_pu}"
                elif raw_pu.endswith("/"):
                    effective_kit["project_url"] = raw_pu.rstrip("/")
                submitted_form_attempts.pop(fp_key, None)
                console.print("  [yellow]↳ Adjusting website URL format and retrying![/yellow]")
                continue

            if act_code == "SWITCH_TO_LOGIN" and switched_auth_count == 0:
                console.print(f"  [yellow]↳ Email already registered on {task.get('domain_name')} — switching to Log In![/yellow]")
                pending_auth_switch = "TO_LOGIN"
                switched_auth_count += 1
                continue
            if act_code == "SWITCH_TO_SIGNUP" and switched_auth_count == 0:
                console.print(f"  [yellow]↳ Account not registered yet on {task.get('domain_name')} — switching to Sign Up![/yellow]")
                pending_auth_switch = "TO_SIGNUP"
                switched_auth_count += 1
                continue
            if act_code == "PAUSE_WRONG_PASSWORD":
                record_playbook_failure(domain_name, reason=err_action["reason"], playbook_path=playbook_path)
                record_auth_attempt(domain_name, auth_screen, "FAILED", playbook_path=playbook_path)
                if teach_mode:
                    t_act, page = _pause_for_teach_mode(
                        context, page, task_label, f"Login failed ({err_action['reason']})",
                        domain_name, platform_family, last_auth_url, failed_selectors_this_task, playbook_path=playbook_path,
                    )
                    if t_act == "resume":
                        playbook = get_site_playbook(domain_name, playbook_path=playbook_path)
                        submitted_form_attempts.clear()
                        continue
                    if t_act == "done":
                        _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Completed in Teach Mode", log_line=f"Teach mode completed on {page.url}")
                        return _close_extra_tabs(context, page, pre_task_pages)
                    _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped in Teach Mode", log_line="Skipped by user in Teach Mode")
                    return _close_extra_tabs(context, page, pre_task_pages)
                _safe_api_update(
                    api, campaign_id, task_id,
                    status="NEEDS_USER_ACTION",
                    submitted_backlink_url=page.url,
                    notes=f"Login failed ({err_action['reason']}): check credentials",
                    log_line=f"Login halted on {err_action['reason']} (did not switch to signup)",
                )
                console.print(f"[yellow]⏭ Login failed #{task.get('order_index')} ({err_action['reason']}) -> next URL[/yellow]")
                return _close_extra_tabs(context, page, pre_task_pages)

            url_changed = page.url.split("#google_vignette")[0] != url_before.split("#google_vignette")[0]
            has_success_banner = any(phr in after_vis_low for phr in SUBMISSION_SUCCESS_PHRASES)
            same_form_still_stuck = (not url_changed) and (after_fp == plan.get("form_fingerprint", "")) and not has_success_banner

            if clicked_submit and not same_form_still_stuck:
                sso_check = detect_human_verification_gate(
                    "",
                    page.url,
                    after_snap.get("page_title") or "",
                    dom_snapshot=after_snap,
                    allow_oauth_consent=allow_oauth_consent,
                    expected_email=expected_project_email,
                )
                if not (sso_check["gated"] and sso_check.get("gate_type") == "SSO_LOGIN_WALL"):
                    form_advanced_after_submit = True
                    if auth_screen in ("LOGIN", "SIGNUP"):
                        outcome_info = verify_login_outcome(
                            url_before,
                            page.url,
                            snapshot,
                            after_snap,
                            http_status=nav_status,
                            expected_email=expected_project_email,
                            expected_username=str(effective_kit.get("username") or "").strip(),
                        )
                        if outcome_info["outcome"] == "AUTHENTICATED":
                            if not authenticated_ok:
                                authenticated_ok = True
                                record_auth_attempt(domain_name, auth_screen, "AUTHENTICATED", playbook_path=playbook_path)
                                _safe_record_site_playbook(
                                    domain_name,
                                    platform_family=platform_family,
                                    auth_url=last_auth_url or None,
                                    verified_email=auth_email,
                                    verified_password=str(effective_kit.get("signup_password") or ""),
                                    playbook_path=playbook_path,
                                )
                        elif outcome_info["outcome"] == "UNCERTAIN":
                            after_screen_u = classify_auth_screen(after_snap, page_url=page.url, http_status=nav_status)
                            after_has_pwd = any(str(f.get("type") or "").lower() == "password" for f in (after_snap.get("fields") or []))
                            if (
                                after_screen_u not in ("MFA_OTP", "EMAIL_VERIFICATION", "PASSWORD_RESET", "ACCESS_DENIED", "RATE_LIMITED")
                                and (url_changed or not after_has_pwd)
                            ):
                                unverified_auth_transition = True
                                console.print(f"  [dim]↳ Auth outcome unverified on {page.url} — checking page for profile/submission forms...[/dim]")
                            else:
                                if teach_mode:
                                    t_act, page = _pause_for_teach_mode(
                                        context, page, task_label, f"Uncertain auth outcome: {outcome_info['reason']}",
                                        domain_name, platform_family, last_auth_url, failed_selectors_this_task, playbook_path=playbook_path,
                                    )
                                    if t_act == "resume":
                                        playbook = get_site_playbook(domain_name, playbook_path=playbook_path)
                                        submitted_form_attempts.clear()
                                        continue
                                    if t_act == "done":
                                        _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Completed in Teach Mode", log_line=f"Teach mode completed on {page.url}")
                                        return _close_extra_tabs(context, page, pre_task_pages)
                                    _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped in Teach Mode", log_line="Skipped by user in Teach Mode")
                                    return _close_extra_tabs(context, page, pre_task_pages)
                                _safe_api_update(
                                    api, campaign_id, task_id,
                                    status="NEEDS_USER_ACTION",
                                    submitted_backlink_url=page.url,
                                    notes=f"Uncertain auth outcome: {outcome_info['reason']}",
                                    log_line=f"Paused on UNCERTAIN auth outcome: {outcome_info['reason']}",
                                )
                                console.print(f"[yellow]⏭ Uncertain auth outcome #{task.get('order_index')} ({outcome_info['reason']}) -> next URL[/yellow]")
                                return _close_extra_tabs(context, page, pre_task_pages)
                    elif is_logged_in_screen(after_snap, page_url=page.url):
                        authenticated_ok = True

            try:
                if _verify_live_backlink_in_html(page.content(), effective_kit, page_url=page.url):
                    _update_browser_hud(page, task_label, "✓ Live backlink verified!", color="#22c55e")
                    _safe_api_update(
                        api, campaign_id, task_id,
                        status="LIVE_VERIFIED",
                        submitted_backlink_url=page.url,
                        notes=f"Live backlink verified on {page.url}",
                        log_line=f"Verified live link to {effective_kit.get('project_url')} on {page.url}",
                    )
                    record_site_playbook(
                        domain_name,
                        platform_family=platform_family,
                        auth_url=last_auth_url or None,
                        profile_or_submit_url=last_backlink_url or page.url,
                        last_status="LIVE_VERIFIED",
                        succeeded=True,
                        playbook_path=playbook_path,
                    )
                    console.print(f"[bold green]✓ LIVE VERIFIED:[/bold green] {page.url}")
                    return _close_extra_tabs(context, page, pre_task_pages)
            except Exception:
                pass

            after_screen_now = classify_auth_screen(after_snap, page_url=page.url, http_status=nav_status)
            if (
                form_advanced_after_submit
                and placed_project_url
                and not after_errs
                and (url_changed or has_success_banner)
                and after_screen_now not in ("LOGIN", "SIGNUP", "AUTH_EMAIL_STEP", "ACCESS_DENIED", "RATE_LIMITED", "PASSWORD_RESET")
            ):
                _update_browser_hud(page, task_label, "✓ Backlink form submitted!", color="#22c55e")
                _safe_api_update(
                    api, campaign_id, task_id,
                    status="SUBMITTED",
                    submitted_backlink_url=page.url,
                    notes="Form submitted with target website URL (pending moderation or profile review)",
                    log_line=f"Submitted {sub_type} form with target URL at {page.url}",
                )
                _safe_record_site_playbook(
                    domain_name,
                    platform_family=platform_family,
                    auth_url=last_auth_url or None,
                    profile_or_submit_url=last_backlink_url or page.url,
                    verified_email=auth_email if authenticated_ok else None,
                    verified_password=str(effective_kit.get("signup_password") or "") if authenticated_ok else None,
                    last_status="SUBMITTED",
                    succeeded=True,
                    playbook_path=playbook_path,
                )
                console.print(f"[bold green]✓ SUBMITTED WITH URL:[/bold green] {page.url}")
                return _close_extra_tabs(context, page, pre_task_pages)

            continue

        # Phase-2 Post-Auth Navigation: Logged in, but no profile/submit form found yet -> probe dashboard/profile URLs!
        if mode == "NO_ACTION" and (authenticated_ok or unverified_auth_transition) and not placed_project_url:
            post_url = _probe_post_auth_dashboard_url(
                context,
                page.url,
                platform_family,
                tried_post_origins,
                playbook_profile_url=str(playbook.get("profile_or_submit_url") or ""),
            )
            if post_url:
                console.print(f"  [cyan]↳ Step {step_num}: Phase-2 Dashboard probe ({platform_family}) ->[/cyan] [bold]{post_url}[/bold]")
                _safe_api_update(api, campaign_id, task_id, status="RUNNING", log_line=f"Probed post-auth dashboard URL: {post_url}")
                if _navigate_resilient(page, post_url, ""):
                    continue

        # No CTA or form found on landing page -> probe direct /register, /signup, /login routes before giving up!
        if mode == "NO_ACTION" and not authenticated_ok:
            probed_url = _probe_direct_auth_url(context, page, page.url, tried_probe_origins)
            if probed_url:
                console.print(f"  [cyan]↳ Step {step_num}: Found direct auth route ->[/cyan] [bold]{probed_url}[/bold]")
                _safe_api_update(api, campaign_id, task_id, status="RUNNING", log_line=f"Probed direct auth URL: {probed_url}")
                if _navigate_resilient(page, probed_url, ""):
                    continue

        if teach_mode:
            t_act, page = _pause_for_teach_mode(
                context, page, task_label,
                f"Agent stopped at {page.url} ({last_validation_err or 'needs manual step'})",
                domain_name, platform_family, last_auth_url, failed_selectors_this_task, playbook_path=playbook_path,
            )
            if t_act == "resume":
                playbook = get_site_playbook(domain_name, playbook_path=playbook_path)
                submitted_form_attempts.clear()
                continue
            if t_act == "done":
                _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Completed in Teach Mode", log_line=f"Teach mode completed on {page.url}")
                return _close_extra_tabs(context, page, pre_task_pages)
            _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped in Teach Mode", log_line="Skipped by user in Teach Mode")
            return _close_extra_tabs(context, page, pre_task_pages)

        break

    if placed_project_url and form_advanced_after_submit:
        email_used = effective_kit.get("contact_email") or "campaign email"
        _safe_api_update(
            api, campaign_id, task_id,
            status="SUBMITTED",
            submitted_backlink_url=page.url,
            notes=f"Form submitted with backlink URL ({email_used})",
            log_line=f"Completed submission transition to {page.url}",
        )
        console.print(f"[green]✓ SUBMITTED (Submitted URL):[/green] {page.url}")
    elif authenticated_ok:
        note_txt = f"Logged in on {domain_name} (saved to playbook), but profile/backlink form not completed at {page.url}"
        _safe_api_update(
            api, campaign_id, task_id,
            status="NEEDS_USER_ACTION",
            submitted_backlink_url=page.url,
            notes=note_txt,
            log_line=note_txt,
        )
        console.print(f"[yellow]⏭ Logged In Only #{task.get('order_index')} ({note_txt[:95]}) -> next URL[/yellow]")
    elif unverified_auth_transition:
        note_txt = f"Uncertain auth outcome on {page.url} (no profile/backlink form found)"
        _safe_api_update(
            api, campaign_id, task_id,
            status="NEEDS_USER_ACTION",
            submitted_backlink_url=page.url,
            notes=note_txt,
            log_line=note_txt,
        )
        console.print(f"[yellow]⏭ Uncertain auth outcome #{task.get('order_index')} ({note_txt[:95]}) -> next URL[/yellow]")
    elif form_advanced_after_submit:
        note_txt = f"Auth step reached {page.url} (password/OTP/profile placement incomplete — review in Chrome)"
        _safe_api_update(
            api, campaign_id, task_id,
            status="NEEDS_USER_ACTION",
            submitted_backlink_url=page.url,
            notes=note_txt,
            log_line=note_txt,
        )
        console.print(f"[yellow]⏭ Incomplete Auth #{task.get('order_index')} ({note_txt[:95]}) -> next URL[/yellow]")
    else:
        note_txt = (
            generate_outreach_summary(discovered_strategy["backlink_type"], page.url, snapshot, effective_kit)
            if (discovered_strategy and discovered_strategy.get("mode") == "outreach")
            else (
                f"Validation error: {last_validation_err}"
                if last_validation_err
                else f"No open public signup/submission form detected on {task.get('domain_name')}"
            )
        )
        _safe_api_update(
            api, campaign_id, task_id,
            status="NEEDS_USER_ACTION",
            submitted_backlink_url=page.url,
            notes=note_txt,
            log_line=f"Auto-deferred {page.url}: {note_txt}",
        )
        console.print(f"[yellow]⏭ Deferred #{task.get('order_index')} ({note_txt[:90]}) -> next URL[/yellow]")

    return _close_extra_tabs(context, page, pre_task_pages)


def _apply_credential_overrides(
    project_kit: Dict[str, Any],
    email_override: str = "",
    password_override: str = "",
) -> Dict[str, Any]:
    updated = dict(project_kit or {})
    if email_override and email_override.strip():
        updated["contact_email"] = email_override.strip()
    if password_override and password_override.strip():
        updated["signup_password"] = password_override.strip()
        updated["_explicit_password_override"] = True
    return updated


def _create_isolated_profile_dir(campaign_id: str) -> str:
    """Create a fresh temporary Chrome profile directory so campaigns never share cookies/storage."""
    safe_cid = re.sub(r"[^a-zA-Z0-9_-]", "", str(campaign_id or "camp"))[:24] or "camp"
    return tempfile.mkdtemp(prefix=f"lp_agent_{safe_cid}_")


def _profile_dir_for_email(base_profile_dir: str, email: str) -> str:
    """
    Return a dedicated persistent Chrome profile directory scoped to `email`
    so different projects' Google accounts never mix in one shared profile.
    Leaves the user's legacy `base_profile_dir` untouched.
    """
    norm_email = str(email or "").strip().lower()
    if not norm_email:
        return base_profile_dir
    parent_dir = os.path.dirname(os.path.abspath(base_profile_dir)) or "./data"
    digest = hashlib.sha256(norm_email.encode("utf-8")).hexdigest()[:12]
    return os.path.join(parent_dir, "agent_browser_profiles", f"acct_{digest}")


def _cleanup_isolated_profile_dir(profile_path: str) -> None:
    """Safely delete ONLY temporary isolated profiles inside system tempdir (never user's persistent profile)."""
    if not profile_path:
        return
    try:
        tmp_root = os.path.realpath(tempfile.gettempdir())
        target = os.path.realpath(profile_path)
        if target.startswith(tmp_root + os.sep) and os.path.basename(target).startswith("lp_agent_"):
            shutil.rmtree(target, ignore_errors=True)
    except Exception:
        pass


def _launch_chrome_context(pw: Any, profile_dir: str, headless: bool) -> Any:
    chrome_candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    detected_chrome_bin = next((p for p in chrome_candidates if os.path.exists(p)), None)
    os.makedirs(profile_dir, exist_ok=True)
    ignore_flags = ["--enable-automation"]
    if sys.platform in ("darwin", "win32"):
        ignore_flags.append("--no-sandbox")
    launch_kwargs: Dict[str, Any] = {
        "user_data_dir": profile_dir,
        "headless": headless,
        "viewport": {"width": 1320, "height": 860},
        "ignore_default_args": ignore_flags,
        "args": ["--disable-blink-features=AutomationControlled"],
    }
    if detected_chrome_bin:
        try:
            return pw.chromium.launch_persistent_context(executable_path=detected_chrome_bin, **launch_kwargs)
        except Exception:
            pass
    return pw.chromium.launch_persistent_context(**launch_kwargs)


def run_test_auth_single_url(
    target_url: str,
    email: str,
    password: str,
    project_url: str = "https://rizeworld.in/",
    brand_name: str = "RizeWorld",
    headless: bool = False,
    imap_password: str = "",
    google_oauth: Optional[bool] = None,
    profile_dir: str = "./data/agent_browser_profile",
    isolated_profile: bool = True,
    teach_mode: bool = False,
    accept_terms: bool = False,
    pdf_path: str = "",
    ppt_path: str = "",
) -> None:
    """Dedicated single-site Login, Signup & Backlink trainer/verifier (`./dataengine agent test-auth`)."""
    pw_sync_mod = importlib.import_module("playwright.sync_api")
    sync_playwright = getattr(pw_sync_mod, "sync_playwright")

    kit: Dict[str, Any] = {
        "project_url": project_url,
        "domain_name": project_url.replace("https://", "").replace("http://", "").split("/")[0],
        "brand_name": brand_name,
        "username": f"{brand_name.lower().replace(' ', '')[:12]}_official",
        "contact_email": email.strip(),
        "signup_password": password.strip(),
        "short_bio": f"{brand_name} official website",
        "long_description": f"{brand_name} resources and digital solutions.",
        "category": "Business & Services",
        "anchor_keywords": [brand_name],
        "authorize_terms_consent": bool(accept_terms),
    }
    if pdf_path and os.path.exists(pdf_path):
        kit["pdf_file_path"] = os.path.abspath(pdf_path)
    if ppt_path and os.path.exists(ppt_path):
        kit["ppt_file_path"] = os.path.abspath(ppt_path)
    sub_info = detect_submission_opportunity(target_url, fetch_live=False)
    synthetic_task = {
        "task_id": "test_auth_001",
        "order_index": 1,
        "target_url": target_url,
        "domain_name": sub_info.get("domain_name") or target_url,
        "lp_da_display": 0.0,
        "submission_type": sub_info.get("primary_type") or "Profile Creation",
        "action_url": sub_info.get("action_url") or target_url,
    }

    console.print(
        Panel(
            f"[bold cyan]RizeMetrics Auth (Login / Signup) Trainer[/bold cyan]\n"
            f"Target Site: [bold]{synthetic_task['action_url']}[/bold]\n"
            f"Email: [green]{email}[/green] | Password: [green]{'*' * len(password)}[/green]",
            border_style="cyan",
        )
    )
    active_profile_dir = (
        _create_isolated_profile_dir("test_auth")
        if isolated_profile
        else _profile_dir_for_email(profile_dir, email.strip())
    )
    try:
        with sync_playwright() as pw:
            context = _launch_chrome_context(pw, profile_dir=active_profile_dir, headless=headless)
            page = context.pages[0] if context.pages else context.new_page()
            # Never automatically enable Google OAuth solely because Chrome has Google cookies;
            # require explicit --google-oauth opt-in.
            use_google_oauth = bool(google_oauth)
            if use_google_oauth and not headless:
                use_google_oauth = _ensure_google_signin_if_requested(
                    context,
                    page,
                    expected_email=email.strip(),
                )
            if use_google_oauth:
                console.print("[cyan]↳ Google OAuth mode active (will auto-prefer Continue with Google when available)[/cyan]")
            try:
                _execute_single_task_playwright(
                    context=context,
                    page=page,
                    api=None,
                    campaign_id="test_auth",
                    task=synthetic_task,
                    project_kit=kit,
                    interactive=False,
                    skip_gated=False,
                    confirm_before_submit=False,
                    imap_password=imap_password,
                    prefer_google_oauth=use_google_oauth,
                    teach_mode=teach_mode,
                )
            finally:
                try:
                    context.close()
                except Exception:
                    pass
                if isolated_profile:
                    _cleanup_isolated_profile_dir(active_profile_dir)
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped by user (Ctrl+C).[/yellow]")


def _run_assisted_system_browser_loop(
    api: AgentApiClient,
    campaign_id: str,
    worker_id: str,
) -> None:
    while True:
        claim = api.claim_next_task(campaign_id, worker_id=worker_id)
        if claim.get("status") != "OK" or not claim.get("task"):
            console.print("[bold green]All pending tasks in this campaign have been processed![/bold green]")
            break
        task = claim["task"]
        url = task.get("action_url") or task.get("target_url")
        webbrowser.open(url)
        api.update_task(campaign_id, task["task_id"], status="NEEDS_USER_ACTION", submitted_backlink_url=url, notes="Opened in browser")
        if not sys.stdin.isatty():
            break
        ans = input("Press [Enter]=mark submitted or 's'=skip: ").strip().lower()
        st = "SKIPPED" if ans in ("s", "skip") else "SUBMITTED"
        api.update_task(campaign_id, task["task_id"], status=st, submitted_backlink_url=url, log_line=f"Marked {st}")


def _resolve_campaign_assets(
    api: AgentApiClient,
    kit: Dict[str, Any],
    temp_asset_dir: str,
    pdf_override: str = "",
    ppt_override: str = "",
) -> Dict[str, Any]:
    """Ensure uploaded PDF/PPT assets (or local CLI overrides) are available as local file paths."""
    updated = dict(kit or {})
    if pdf_override and os.path.exists(pdf_override):
        updated["pdf_file_path"] = os.path.abspath(pdf_override)
    elif updated.get("pdf_asset_id") and not (updated.get("pdf_file_path") and os.path.exists(str(updated.get("pdf_file_path")))):
        dl = api.download_asset(str(updated["pdf_asset_id"]), temp_asset_dir)
        if dl:
            updated["pdf_file_path"] = dl

    if ppt_override and os.path.exists(ppt_override):
        updated["ppt_file_path"] = os.path.abspath(ppt_override)
    elif updated.get("ppt_asset_id") and not (updated.get("ppt_file_path") and os.path.exists(str(updated.get("ppt_file_path")))):
        dl = api.download_asset(str(updated["ppt_asset_id"]), temp_asset_dir)
        if dl:
            updated["ppt_file_path"] = dl
    return updated


def run_local_browser_agent(
    campaign_id: str = "latest",
    server_url: str = "https://rizemetricstool.com",
    email: str = "",
    password: str = "",
    headless: bool = False,
    skip_gated: bool = False,
    interactive: bool = False,
    confirm_before_submit: bool = False,
    reset_unfinished: bool = False,
    reset_all: bool = False,
    imap_password: str = "",
    google_oauth: Optional[bool] = None,
    profile_dir: str = "./data/agent_browser_profile",
    isolated_profile: bool = True,
    teach_mode: bool = False,
    accept_terms: bool = False,
    pdf_path: str = "",
    ppt_path: str = "",
) -> None:
    """Entry point for `./dataengine agent run`."""
    worker_id = f"desktop-{os.uname().nodename if hasattr(os, 'uname') else 'local'}"
    api = AgentApiClient(server_url, worker_id=worker_id)
    if not password:
        password = os.environ.get("LP_AUTH_PASSWORD", "").strip()

    try:
        camp = api.get_campaign(campaign_id or "latest")
    except httpx.HTTPStatusError as http_exc:
        if http_exc.response.status_code == 404:
            console.print(
                Panel(
                    f"[bold yellow]No Active Campaign Found on {server_url}[/bold yellow]\n\n"
                    "Pehle Web Dashboard par Campaign Queue create karein:\n"
                    f"  1. Open [bold cyan]{server_url}[/bold cyan] in your browser\n"
                    "  2. Upload CSV -> Click [bold green]🤖 Start Backlink Agent[/bold green]\n"
                    "  3. Phir run karein: [bold cyan]./dataengine agent run --server https://rizemetricstool.com[/bold cyan]",
                    border_style="yellow",
                )
            )
            raise SystemExit(1)
        console.print(f"[bold red]Server error on {server_url}:[/bold red] {sanitize_exception(http_exc)}")
        raise SystemExit(1)
    except Exception as exc:
        console.print(f"[bold red]Could not connect to server {server_url}:[/bold red] {sanitize_exception(exc)}")
        raise SystemExit(1)

    if camp.get("status") == "FAILED" or not camp.get("campaign_id"):
        console.print(f"[bold red]Campaign '{campaign_id}' not found on {server_url}.[/bold red]")
        raise SystemExit(1)

    campaign_id = str(camp["campaign_id"])
    if reset_unfinished or reset_all:
        try:
            api.reset_unfinished(campaign_id, include_submitted=bool(reset_all))
            camp = api.get_campaign(campaign_id)
        except Exception:
            pass

    summary = camp.get("summary") or {}
    camp_kit = _apply_credential_overrides(camp.get("project_kit") or {}, email_override=email, password_override=password)
    console.print(
        Panel(
            f"[bold green]RizeMetrics Autonomous Login, Signup & Backlink Agent[/bold green]\n"
            f"[white]Campaign ID:[/white] [cyan]{campaign_id}[/cyan]\n"
            f"[white]Project Website:[/white] [bold]{camp.get('project_url')}[/bold] ({camp.get('brand_name')})\n"
            f"[white]Auth Email:[/white] [bold cyan]{camp_kit.get('contact_email')}[/bold cyan] | Password Override: {'Yes (CLI)' if password else 'Campaign Kit'}\n"
            f"[white]Queue Status:[/white] {summary.get('pending', 0)} Pending / {summary.get('total', 0)} Total URLs",
            border_style="green",
        )
    )

    try:
        pw_sync_mod = importlib.import_module("playwright.sync_api")
        sync_playwright = getattr(pw_sync_mod, "sync_playwright")
    except (ImportError, AttributeError):
        console.print("[yellow]Playwright missing — running assisted browser mode.[/yellow]")
        _run_assisted_system_browser_loop(api, campaign_id, worker_id=worker_id)
        return

    current_task_id: Optional[str] = None
    temp_asset_dir = tempfile.mkdtemp(prefix="lp_assets_")
    expected_email = str(camp_kit.get("contact_email") or "").strip()
    active_profile_dir = (
        _create_isolated_profile_dir(campaign_id)
        if isolated_profile
        else _profile_dir_for_email(profile_dir, expected_email)
    )
    try:
        with sync_playwright() as pw:
            try:
                context = _launch_chrome_context(pw, profile_dir=active_profile_dir, headless=headless)
            except Exception as launch_err:
                console.print(f"[red]Browser launch failed: {sanitize_exception(launch_err)}[/red]")
                _run_assisted_system_browser_loop(api, campaign_id, worker_id=worker_id)
                return

            page = context.pages[0] if context.pages else context.new_page()
            # Never automatically enable Google OAuth solely because Chrome has Google cookies;
            # require explicit --google-oauth opt-in.
            use_google_oauth = bool(google_oauth)
            if use_google_oauth and not headless and not skip_gated:
                use_google_oauth = _ensure_google_signin_if_requested(
                    context,
                    page,
                    expected_email=expected_email,
                )
            if use_google_oauth:
                console.print("[bold cyan]↳ Google OAuth mode active — agent will prefer Continue with Google where available![/bold cyan]")
            else:
                console.print("[dim]Tip: Pass --google-oauth to sign into Google first and prefer 'Continue with Google' on supported sites.[/dim]")
            opened_first_task_tab = False
            try:
                while True:
                    claim = api.claim_next_task(campaign_id, worker_id=worker_id)
                    if claim.get("status") == "QUEUE_EMPTY" or not claim.get("task"):
                        final_camp = api.get_campaign(campaign_id)
                        fsum = final_camp.get("summary") or {}
                        console.print(
                            Panel(
                                f"[bold green]Campaign Queue Completed![/bold green]\n"
                                f"Submitted / Live Verified: [bold green]{fsum.get('completed_total', 0)}[/bold green] | "
                                f"Needs Manual Review: [bold yellow]{fsum.get('needs_user_action', 0)}[/bold yellow] | "
                                f"Skipped: {fsum.get('skipped', 0)} | Failed: {fsum.get('failed', 0)}",
                                border_style="green",
                            )
                        )
                        break

                    if opened_first_task_tab:
                        page = context.new_page()
                        try:
                            page.bring_to_front()
                        except Exception:
                            pass
                    opened_first_task_tab = True

                    current_task_id = claim["task"]["task_id"]
                    merged_kit = _apply_credential_overrides(
                        claim.get("project_kit") or {},
                        email_override=email,
                        password_override=password,
                    )
                    if accept_terms:
                        merged_kit["authorize_terms_consent"] = True
                    merged_kit = _resolve_campaign_assets(
                        api,
                        merged_kit,
                        temp_asset_dir,
                        pdf_override=pdf_path,
                        ppt_override=ppt_path,
                    )
                    page = _execute_single_task_playwright(
                        context=context,
                        page=page,
                        api=api,
                        campaign_id=campaign_id,
                        task=claim["task"],
                        project_kit=merged_kit,
                        interactive=interactive and not skip_gated,
                        skip_gated=bool(skip_gated or headless),
                        confirm_before_submit=confirm_before_submit,
                        imap_password=imap_password,
                        prefer_google_oauth=use_google_oauth,
                        teach_mode=teach_mode,
                    )
                    current_task_id = None
                    time.sleep(0.6)
            finally:
                try:
                    context.close()
                except BaseException:
                    pass
                if isolated_profile:
                    _cleanup_isolated_profile_dir(active_profile_dir)
                shutil.rmtree(temp_asset_dir, ignore_errors=True)
    except KeyboardInterrupt:
        if current_task_id:
            _safe_api_update(
                api, campaign_id, current_task_id,
                status="PENDING",
                log_line="Paused by Ctrl+C — returned to PENDING queue",
            )
        console.print("\n[bold yellow]⏹ Agent paused cleanly (Ctrl+C). Current unfinished URL returned to PENDING queue![/bold yellow]")
    except Exception as outer_exc:
        if "TargetClosedError" in type(outer_exc).__name__ or "closed" in str(outer_exc).lower():
            if current_task_id:
                _safe_api_update(
                    api, campaign_id, current_task_id,
                    status="PENDING",
                    log_line="Browser closed — returned to PENDING queue",
                )
            console.print("\n[bold yellow]⏹ Chrome window closed. Progress saved — run the command again anytime to resume![/bold yellow]")
        else:
            raise


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="RizeMetrics Autonomous Chrome Backlink Agent")
    parser.add_argument("--campaign", default="latest", help="Campaign ID (defaults to 'latest')")
    parser.add_argument("--server", default="https://rizemetricstool.com", help="Dashboard server URL")
    parser.add_argument("--email", default="", help="Override login/signup email")
    parser.add_argument("--password", default="", help="Override login/signup password")
    parser.add_argument("--headless", action="store_true", help="Run headless")
    parser.add_argument("--interactive", action="store_true", help="Wait for terminal Enter on gated sites")
    parser.add_argument("--reset-unfinished", action="store_true", help="Re-queue FAILED/RUNNING/NEEDS_USER_ACTION tasks back to PENDING")
    parser.add_argument("--confirm-before-submit", action="store_true", help="Pause before final Submit click")
    args = parser.parse_args()

    run_local_browser_agent(
        campaign_id=args.campaign,
        server_url=args.server,
        email=args.email,
        password=args.password,
        headless=args.headless,
        interactive=args.interactive,
        reset_unfinished=args.reset_unfinished,
        confirm_before_submit=args.confirm_before_submit,
    )
