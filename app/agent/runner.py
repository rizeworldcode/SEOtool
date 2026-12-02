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

import importlib
import os
import sys
import time
import webbrowser
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urljoin

import httpx
from rich.console import Console
from rich.panel import Panel

from app.agent.dom_planner import (
    EMAIL_VERIFICATION_SENT_MARKERS,
    LOGIN_TO_SIGNUP_ERROR_MARKERS,
    SIGNUP_TO_LOGIN_ERROR_MARKERS,
    detect_human_verification_gate,
    is_logged_in_screen,
    plan_form_actions,
)
from app.authority.submission_classifier import detect_submission_opportunity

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

  let visibleCaptchaReason = '';
  document.querySelectorAll('iframe, .cf-turnstile, .g-recaptcha, .h-captcha, altcha-widget').forEach(el => {
    if (visibleCaptchaReason || !isVisible(el)) return;
    const rect = el.getBoundingClientRect();
    const src = ((el.getAttribute('src') || '') + ' ' + (el.className || '')).toLowerCase();
    if (src.includes('recaptcha/api2/anchor') && src.includes('size=invisible')) return;
    if (el.closest('.grecaptcha-badge')) return;
    if (src.includes('recaptcha/api2/bframe') && rect.width > 200 && rect.height > 200) {
      visibleCaptchaReason = 'Google reCAPTCHA image challenge visible';
    } else if (src.includes('recaptcha/api2/anchor') && rect.width >= 240 && rect.height >= 60) {
      visibleCaptchaReason = 'Google reCAPTCHA checkbox visible';
    } else if ((src.includes('challenges.cloudflare.com') || src.includes('cf-turnstile')) && rect.width >= 180 && rect.height >= 40) {
      visibleCaptchaReason = 'Cloudflare Turnstile verification visible';
    } else if (src.includes('hcaptcha.com') || src.includes('h-captcha')) {
      visibleCaptchaReason = 'hCaptcha verification visible';
    } else if (el.tagName.toLowerCase() === 'altcha-widget') {
      visibleCaptchaReason = 'Altcha verification visible';
    }
  });

  const fields = [];
  document.querySelectorAll('input, textarea, select, [contenteditable="true"], [role="textbox"], [role="checkbox"]').forEach((el, i) => {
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

    const opts = tag === 'select'
      ? Array.from(el.options || []).slice(0, 50).map(o => ({ value: o.value, text: (o.innerText || '').trim() }))
      : [];
    const curVal = isRich ? (el.innerText || '').trim() : String(el.value || '').trim();
    const maxLen = Number(el.getAttribute('maxlength') || 0);

    fields.push({
      selector: cssPath(el, i, 'fld'),
      form_idx: getFormIdx(el),
      tag: tag,
      role: roleAttr,
      type: (el.getAttribute('type') || (roleAttr === 'checkbox' ? 'checkbox' : (tag === 'textarea' ? 'textarea' : 'text'))).toLowerCase(),
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || '',
      aria_label: el.getAttribute('aria-label') || '',
      autocomplete: el.getAttribute('autocomplete') || '',
      required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
      label: labelTxt.replace(/\\s+/g, ' ').trim().slice(0, 120),
      current_value: curVal.slice(0, 140),
      maxlength: Number.isFinite(maxLen) && maxLen > 0 ? maxLen : 0,
      options: opts
    });
  });

  const buttons = [];
  document.querySelectorAll('button, input[type="submit"], input[type="button"], a[role="button"], div[role="button"], span[role="button"]').forEach((el, i) => {
    if (el.closest('#lp-agent-hud') || !isVisible(el) || el.disabled) return;
    if (el.getAttribute('aria-disabled') === 'true') return;
    const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    if (!txt || txt.length > 90) return;
    buttons.push({
      selector: cssPath(el, i, 'btn'),
      form_idx: getFormIdx(el),
      type: (el.getAttribute('type') || 'button').toLowerCase(),
      text: txt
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
  document.querySelectorAll('[role="alert"], .error, .error-message, .invalid-feedback, .field-error, [data-test-id*="error"]').forEach(el => {
    if (!isVisible(el)) return;
    const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
    if (t && t.length >= 4 && t.length <= 160 && !validationErrors.includes(t)) {
      validationErrors.push(t);
    }
  });

  const h1El = document.querySelector('h1');
  const bodySample = (document.body ? (document.body.innerText || '') : '').replace(/\\s+/g, ' ').slice(0, 2800);
  return {
    page_title: document.title || '',
    h1: h1El ? (h1El.innerText || '').trim().slice(0, 140) : '',
    visible_captcha_reason: visibleCaptchaReason,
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
    "account created",
    "welcome to",
    "onboarding",
)


def _update_browser_hud(page: Any, title: str, detail: str, color: str = "#4f46e5") -> None:
    try:
        page.evaluate(
            """([t, d, c]) => {
              let hud = document.getElementById('lp-agent-hud');
              if (!hud) {
                hud = document.createElement('div');
                hud.id = 'lp-agent-hud';
                hud.style.cssText = 'position:fixed;top:12px;right:12px;z-index:2147483647;background:#0f172a;color:#f8fafc;padding:10px 14px;border-radius:12px;font-family:system-ui,-apple-system,sans-serif;font-size:12px;line-height:1.4;box-shadow:0 10px 25px rgba(0,0,0,0.35);border-left:4px solid ' + c + ';max-width:340px;pointer-events:none;';
                document.documentElement.appendChild(hud);
              }
              hud.style.borderLeftColor = c;
              hud.innerHTML = '<div style="font-weight:700;color:#bef264;">🤖 ' + t + '</div><div style="color:#cbd5e1;margin-top:2px;">' + d + '</div>';
            }""",
            [title[:80], detail[:140], color],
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


def _fill_field_atomic(page: Any, selector: str, value: str, action_type: str = "fill") -> bool:
    _highlight_element(page, selector)
    loc = page.locator(selector).first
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
        page.wait_for_timeout(700)


class AgentApiClient:
    """HTTP bridge syncing the local Chrome runner with the Web Dashboard server."""

    def __init__(self, server_url: str):
        self.base_url = server_url.rstrip("/")
        self.http = httpx.Client(timeout=20.0, follow_redirects=True)

    def get_campaign(self, campaign_id: str) -> Dict[str, Any]:
        resp = self.http.get(f"{self.base_url}/api/agent/campaigns/{campaign_id}")
        resp.raise_for_status()
        return resp.json()

    def claim_next_task(self, campaign_id: str, worker_id: str) -> Dict[str, Any]:
        resp = self.http.post(
            f"{self.base_url}/api/agent/next-task",
            json={"campaign_id": campaign_id, "worker_id": worker_id},
        )
        resp.raise_for_status()
        return resp.json()

    def reset_unfinished(self, campaign_id: str) -> Dict[str, Any]:
        resp = self.http.post(
            f"{self.base_url}/api/agent/reset-tasks",
            json={"campaign_id": campaign_id},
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
        resp = self.http.post(
            f"{self.base_url}/api/agent/update-task",
            json={
                "campaign_id": campaign_id,
                "task_id": task_id,
                "status": status,
                "submitted_backlink_url": submitted_backlink_url,
                "notes": notes,
                "log_line": log_line,
            },
        )
        resp.raise_for_status()
        return resp.json()


def _wait_or_prompt_on_gate(
    page: Any,
    gate: Dict[str, Any],
    task_label: str,
    interactive: bool,
    gate_wait_seconds: int = 12,
) -> str:
    reason = str(gate.get("reason") or "Verification required")
    if gate.get("gate_type") == "SSO_LOGIN_WALL" and not interactive:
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

    console.print(f"[yellow]⏸ {reason} — waiting {gate_wait_seconds}s for optional manual click before auto-advancing...[/yellow]")
    deadline = time.time() + gate_wait_seconds
    while time.time() < deadline:
        rem = max(1, int(deadline - time.time()))
        _update_browser_hud(
            page,
            task_label,
            f"{reason}. Click manually in {rem}s or auto-advancing...",
            color="#f59e0b",
        )
        page.wait_for_timeout(2000)
        try:
            snap = page.evaluate(DOM_EXTRACTION_JS)
            g = detect_human_verification_gate("", page.url, page.title(), dom_snapshot=snap)
            if not g["gated"]:
                console.print("[green]✓ Verification cleared — resuming automation![/green]")
                return "cleared"
        except Exception:
            break
    return "defer"


def _verify_live_backlink_in_html(html_text: str, project_kit: Dict[str, Any]) -> bool:
    proj_domain = str(project_kit.get("domain_name") or "").lower().strip()
    if not proj_domain:
        return False
    low = (html_text or "").lower()
    return f"//{proj_domain}" in low or f".{proj_domain}" in low


def _navigate_resilient(page: Any, primary_url: str, fallback_url: str) -> bool:
    candidates: List[str] = [primary_url]
    if fallback_url and fallback_url.rstrip("/") != primary_url.rstrip("/"):
        candidates.append(fallback_url)

    for idx, url in enumerate(candidates):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=18000)
            page.wait_for_timeout(1200)
            if resp is not None and resp.status in (404, 410, 500, 502) and idx + 1 < len(candidates):
                continue
            return True
        except Exception:
            try:
                page.goto(url, wait_until="commit", timeout=12000)
                page.wait_for_timeout(2000)
                return True
            except Exception:
                continue
    return False


def _close_extra_tabs(context: Any, main_page: Any) -> Any:
    pages = list(context.pages)
    if not pages:
        return context.new_page()
    keep = main_page if main_page in pages else pages[0]
    for p in pages:
        if p != keep:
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


def _execute_single_task_playwright(
    context: Any,
    page: Any,
    api: Optional[AgentApiClient],
    campaign_id: str,
    task: Dict[str, Any],
    project_kit: Dict[str, Any],
    interactive: bool = False,
    confirm_before_submit: bool = False,
) -> Any:
    task_id = task["task_id"]
    target_url = str(task.get("target_url") or "")
    sub_type = str(task.get("submission_type") or "Profile Creation")
    action_url = str(task.get("action_url") or target_url)

    if target_url:
        upgraded = detect_submission_opportunity(target_url, fetch_live=False)
        if upgraded.get("primary_type") and upgraded["primary_type"] != "Editorial / Outreach Only":
            sub_type = str(upgraded["primary_type"])
            action_url = str(upgraded.get("action_url") or target_url)

    if any(ro in target_url.lower() for ro in ("acrobat.adobe.com/id/", "drive.google.com/file/", "dropbox.com/s/")):
        _safe_api_update(
            api, campaign_id, task_id,
            status="SKIPPED",
            notes="Read-only shared file viewer link (no public backlink submission)",
            log_line="Auto-skipped read-only viewer URL",
        )
        console.print(f"[dim]⏭ Skipped read-only viewer URL: {target_url}[/dim]")
        return page

    task_label = f"Task #{task.get('order_index')} • {task.get('domain_name')}"
    console.print(
        f"\n[bold cyan]▶ {task_label}[/bold cyan] — [bold]{action_url}[/bold] ([magenta]{sub_type}[/magenta] | DA {task.get('lp_da_display')})"
    )

    if not _navigate_resilient(page, action_url, target_url):
        _safe_api_update(
            api, campaign_id, task_id,
            status="FAILED",
            notes=f"Site unreachable or timed out ({action_url})",
            log_line=f"Navigation timed out on {action_url}",
        )
        console.print(f"[red]✗ Timed out loading {action_url} — moving to next URL[/red]")
        return page

    clicked_signatures: Set[str] = set()
    submitted_form_attempts: Dict[str, int] = {}
    username_attempt = 0
    form_advanced_after_submit = False
    authenticated_ok = False
    placed_project_url = False
    last_validation_err = ""
    pending_auth_switch = ""
    switched_auth_count = 0

    for step_num in range(1, 9):
        try:
            page.evaluate(COOKIE_DISMISS_JS)
        except Exception:
            pass

        _update_browser_hud(page, task_label, f"Step {step_num}/8 ({sub_type}) — Checking auth & forms...")
        snapshot = _wait_for_spa_hydration(page, max_wait_ms=3800 if step_num <= 2 else 2200)
        title_now = snapshot.get("page_title") or ""
        val_errors = snapshot.get("validation_errors") or []
        vis_low = str(snapshot.get("visible_text_sample") or "").lower()
        err_blob = (" ".join(val_errors) + " " + vis_low[:1200]).lower()

        if val_errors:
            last_validation_err = val_errors[0]

        # Detect email verification link sent screen right after Signup submit!
        if form_advanced_after_submit and any(tok in vis_low for tok in EMAIL_VERIFICATION_SENT_MARKERS) and not (snapshot.get("fields") or []):
            email_used = project_kit.get("contact_email") or "campaign email"
            _update_browser_hud(page, task_label, f"✓ Signed up! Verify link sent to {email_used}", color="#16a34a")
            _safe_api_update(
                api, campaign_id, task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=f"Account created with {email_used} — verify inbox link, then re-run to auto-login & add backlink",
                log_line=f"Signup succeeded; verification email sent to {email_used}",
            )
            console.print(f"[bold green]✓ SIGNED UP (Verify Inbox):[/bold green] Confirmation sent to {email_used}")
            return _close_extra_tabs(context, page)

        gate = detect_human_verification_gate("", page.url, title_now, dom_snapshot=snapshot)
        if gate["gated"]:
            _safe_api_update(
                api, campaign_id, task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=gate["reason"],
                log_line=f"Step {step_num}: {gate['reason']}",
            )
            outcome = _wait_or_prompt_on_gate(page, gate, task_label, interactive=interactive)
            if outcome == "defer":
                console.print(f"[yellow]⏭ Deferred #{task.get('order_index')} ({gate['reason']}) -> advancing to next URL[/yellow]")
                return _close_extra_tabs(context, page)
            if outcome == "skip":
                _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped at verification gate", log_line="Skipped by user")
                return _close_extra_tabs(context, page)
            if outcome == "done":
                _safe_api_update(api, campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Submitted manually", log_line="Marked submitted by user")
                return _close_extra_tabs(context, page)
            snapshot = _wait_for_spa_hydration(page, max_wait_ms=2000)

        # Track whether user is now authenticated
        if form_advanced_after_submit and is_logged_in_screen(snapshot, page_url=page.url):
            if not authenticated_ok:
                authenticated_ok = True
                console.print(f"  [bold green]↳ Step {step_num}: Auth Succeeded (Logged In)[/bold green] on {page.url}")
            try:
                if _verify_live_backlink_in_html(page.content(), project_kit):
                    _update_browser_hud(page, task_label, "✓ Live backlink verified!", color="#22c55e")
                    _safe_api_update(
                        api, campaign_id, task_id,
                        status="LIVE_VERIFIED",
                        submitted_backlink_url=page.url,
                        notes=f"Live backlink verified on {page.url}",
                        log_line=f"Verified live link to {project_kit.get('project_url')} on {page.url}",
                    )
                    console.print(f"[bold green]✓ LIVE VERIFIED:[/bold green] {page.url}")
                    return _close_extra_tabs(context, page)
            except Exception:
                pass

        plan = plan_form_actions(
            snapshot,
            project_kit=project_kit,
            submission_type=sub_type,
            already_registered=authenticated_ok or form_advanced_after_submit,
            clicked_signatures=clicked_signatures,
            username_attempt=username_attempt,
            page_url=page.url,
            force_auth_switch=pending_auth_switch,
        )
        pending_auth_switch = ""
        mode = plan.get("mode")
        auth_screen = plan.get("auth_screen") or "LANDING"

        if mode == "NEEDS_USER_FILE":
            _safe_api_update(
                api, campaign_id, task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=plan["reason"],
                log_line=plan["reason"],
            )
            console.print(f"[yellow]⏭ #{task.get('order_index')} requires media file upload — advancing[/yellow]")
            return _close_extra_tabs(context, page)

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
                    page.locator(nav_sel).first.click(timeout=4500)
                    clicked_ok = True
                except Exception:
                    clicked_ok = False
            if not clicked_ok and nav_href:
                abs_target = urljoin(page.url, nav_href)
                clicked_ok = _navigate_resilient(page, abs_target, "")
            if clicked_ok:
                page.wait_for_timeout(2000)
                if len(context.pages) > prev_pages_len:
                    page = context.pages[-1]
                    page.wait_for_timeout(1200)
                continue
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
                    _safe_api_update(
                        api, campaign_id, task_id,
                        status="NEEDS_USER_ACTION",
                        submitted_backlink_url=page.url,
                        notes=reason_msg,
                        log_line=f"Stopped repeating {auth_screen} form on {page.url}: {reason_msg}",
                    )
                    console.print(f"[yellow]⏭ Stopped {auth_screen} form #{task.get('order_index')} ({reason_msg[:85]}) -> next URL[/yellow]")
                    return _close_extra_tabs(context, page)

            submitted_form_attempts[fp_key] = prev_tries + 1
            filled_purposes = []
            last_filled_sel = ""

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
                    if purpose == "project_url":
                        placed_project_url = True
                except Exception:
                    continue

            if not filled_purposes:
                break

            console.print(f"  [green]↳ Step {step_num} [{auth_screen}]:[/green] Filled [bold]{', '.join(filled_purposes)}[/bold]")
            _safe_api_update(
                api, campaign_id, task_id,
                status="RUNNING",
                log_line=f"Step {step_num} [{auth_screen}]: Filled {', '.join(filled_purposes)}",
            )

            if confirm_before_submit and sys.stdin.isatty():
                ans = input("Submit pre-filled form? ([Enter]=yes / s=skip): ").strip().lower()
                if ans in ("s", "skip"):
                    _safe_api_update(api, campaign_id, task_id, status="SKIPPED", notes="Skipped before submit", log_line="Skipped by user")
                    return _close_extra_tabs(context, page)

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

            # Check immediate Signup <-> Login switch signals right after submitting!
            if auth_screen == "SIGNUP" and switched_auth_count == 0 and any(w in after_err_blob for w in SIGNUP_TO_LOGIN_ERROR_MARKERS):
                console.print(f"  [yellow]↳ Email already registered on {task.get('domain_name')} — switching to Log In![/yellow]")
                pending_auth_switch = "TO_LOGIN"
                switched_auth_count += 1
                continue
            if auth_screen == "LOGIN" and switched_auth_count == 0 and any(w in after_err_blob for w in LOGIN_TO_SIGNUP_ERROR_MARKERS):
                console.print(f"  [yellow]↳ Account not registered yet on {task.get('domain_name')} — switching to Sign Up![/yellow]")
                pending_auth_switch = "TO_SIGNUP"
                switched_auth_count += 1
                continue

            url_changed = page.url.split("#")[0] != url_before.split("#")[0]
            has_success_banner = any(phr in after_vis_low for phr in SUBMISSION_SUCCESS_PHRASES)
            same_form_still_stuck = (not url_changed) and (after_fp == plan.get("form_fingerprint", "")) and not has_success_banner

            if clicked_submit and not same_form_still_stuck:
                sso_check = detect_human_verification_gate("", page.url, after_snap.get("page_title") or "", dom_snapshot=after_snap)
                if not (sso_check["gated"] and sso_check.get("gate_type") == "SSO_LOGIN_WALL"):
                    form_advanced_after_submit = True
                    if is_logged_in_screen(after_snap, page_url=page.url):
                        authenticated_ok = True

            try:
                if _verify_live_backlink_in_html(page.content(), project_kit):
                    _update_browser_hud(page, task_label, "✓ Live backlink verified!", color="#22c55e")
                    _safe_api_update(
                        api, campaign_id, task_id,
                        status="LIVE_VERIFIED",
                        submitted_backlink_url=page.url,
                        notes=f"Live backlink verified on {page.url}",
                        log_line=f"Verified live link to {project_kit.get('project_url')} on {page.url}",
                    )
                    console.print(f"[bold green]✓ LIVE VERIFIED:[/bold green] {page.url}")
                    return _close_extra_tabs(context, page)
            except Exception:
                pass

            if form_advanced_after_submit and placed_project_url:
                _update_browser_hud(page, task_label, "✓ Backlink form submitted!", color="#22c55e")
                _safe_api_update(
                    api, campaign_id, task_id,
                    status="SUBMITTED",
                    submitted_backlink_url=page.url,
                    notes="Form submitted with target website URL (pending moderation or profile review)",
                    log_line=f"Submitted {sub_type} form with target URL at {page.url}",
                )
                console.print(f"[bold green]✓ SUBMITTED WITH URL:[/bold green] {page.url}")
                return _close_extra_tabs(context, page)

            continue

        break

    if authenticated_ok or form_advanced_after_submit:
        email_used = project_kit.get("contact_email") or "campaign email"
        _safe_api_update(
            api, campaign_id, task_id,
            status="SUBMITTED",
            submitted_backlink_url=page.url,
            notes=f"{'Logged in / Signed up' if authenticated_ok else 'Auth form completed'} ({email_used}) — add profile URL if prompted",
            log_line=f"Completed auth/submission transition to {page.url}",
        )
        console.print(f"[green]✓ SUBMITTED ({'Authenticated' if authenticated_ok else 'Auth Completed'}):[/green] {page.url}")
    else:
        note_txt = (
            f"Validation error: {last_validation_err}"
            if last_validation_err
            else f"No open public signup/submission form detected on {task.get('domain_name')}"
        )
        _safe_api_update(
            api, campaign_id, task_id,
            status="NEEDS_USER_ACTION",
            submitted_backlink_url=page.url,
            notes=note_txt,
            log_line=f"Auto-deferred {page.url}: {note_txt}",
        )
        console.print(f"[yellow]⏭ Deferred #{task.get('order_index')} ({note_txt[:90]}) -> next URL[/yellow]")

    return _close_extra_tabs(context, page)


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
    return updated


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
    profile_dir: str = "./data/agent_browser_profile",
) -> None:
    """Dedicated single-site Login & Signup trainer/verifier (`./dataengine agent test-auth`)."""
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
    }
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
    try:
        with sync_playwright() as pw:
            context = _launch_chrome_context(pw, profile_dir=profile_dir, headless=headless)
            page = context.pages[0] if context.pages else context.new_page()
            try:
                _execute_single_task_playwright(
                    context=context,
                    page=page,
                    api=None,
                    campaign_id="test_auth",
                    task=synthetic_task,
                    project_kit=kit,
                    interactive=False,
                    confirm_before_submit=False,
                )
            finally:
                try:
                    context.close()
                except Exception:
                    pass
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


def run_local_browser_agent(
    campaign_id: str = "latest",
    server_url: str = "https://rizemetricstool.com",
    email: str = "",
    password: str = "",
    headless: bool = False,
    skip_gated: bool = True,
    interactive: bool = False,
    confirm_before_submit: bool = False,
    reset_unfinished: bool = False,
    profile_dir: str = "./data/agent_browser_profile",
) -> None:
    """Entry point for `./dataengine agent run`."""
    api = AgentApiClient(server_url)
    worker_id = f"desktop-{os.uname().nodename if hasattr(os, 'uname') else 'local'}"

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
        console.print(f"[bold red]Server error on {server_url}:[/bold red] {http_exc}")
        raise SystemExit(1)
    except Exception as exc:
        console.print(f"[bold red]Could not connect to server {server_url}:[/bold red] {exc}")
        raise SystemExit(1)

    if camp.get("status") == "FAILED" or not camp.get("campaign_id"):
        console.print(f"[bold red]Campaign '{campaign_id}' not found on {server_url}.[/bold red]")
        raise SystemExit(1)

    campaign_id = str(camp["campaign_id"])
    if reset_unfinished:
        try:
            api.reset_unfinished(campaign_id)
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
    try:
        with sync_playwright() as pw:
            try:
                context = _launch_chrome_context(pw, profile_dir=profile_dir, headless=headless)
            except Exception as launch_err:
                console.print(f"[red]Browser launch failed: {launch_err}[/red]")
                _run_assisted_system_browser_loop(api, campaign_id, worker_id=worker_id)
                return

            page = context.pages[0] if context.pages else context.new_page()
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

                    current_task_id = claim["task"]["task_id"]
                    merged_kit = _apply_credential_overrides(
                        claim.get("project_kit") or {},
                        email_override=email,
                        password_override=password,
                    )
                    page = _execute_single_task_playwright(
                        context=context,
                        page=page,
                        api=api,
                        campaign_id=campaign_id,
                        task=claim["task"],
                        project_kit=merged_kit,
                        interactive=interactive and not skip_gated,
                        confirm_before_submit=confirm_before_submit,
                    )
                    current_task_id = None
                    time.sleep(0.6)
            finally:
                try:
                    context.close()
                except Exception:
                    pass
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
