"""
LinkPilot AI — Fully Autonomous Visible-Chrome Backlink Submission Agent Runner.
app/agent/runner.py

Executes multi-step browser automation across an entire Campaign Queue end-to-end:
  - Launches visible Google Chrome / Chromium on Mac/PC with a live on-screen status HUD
  - Automatically dismisses cookie banners, clicks Signup / Submit / Email-Modal CTAs,
    fills React/Vue/HTML forms with realistic keystrokes, advances multi-step wizards,
    navigates to Profile/Bio settings to place the project backlink, and verifies live links
  - Non-blocking by default: never freezes the queue waiting for terminal keyboard input.
    If a visible CAPTCHA/Turnstile/OTP appears, waits briefly (15s) in case the user clicks it
    in Chrome (never attempts to solve/bypass it), then marks `NEEDS_USER_ACTION` and moves
    automatically to the next URL until all queued URLs finish.
"""

from __future__ import annotations

import importlib
import os
import sys
import time
import webbrowser
from typing import Any, Dict, Set
from urllib.parse import urljoin

import httpx
from rich.console import Console
from rich.panel import Panel

from app.agent.dom_planner import detect_human_verification_gate, plan_form_actions
from app.authority.submission_classifier import detect_submission_opportunity

console = Console()

DOM_EXTRACTION_JS = """
() => {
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

  // Detect ONLY genuinely visible CAPTCHA / Turnstile / hCaptcha challenge widgets on screen
  let visibleCaptchaReason = '';
  document.querySelectorAll('iframe, .cf-turnstile, .g-recaptcha, .h-captcha, altcha-widget').forEach(el => {
    if (visibleCaptchaReason || !isVisible(el)) return;
    const rect = el.getBoundingClientRect();
    const src = ((el.getAttribute('src') || '') + ' ' + (el.className || '')).toLowerCase();
    // Ignore tiny/offscreen invisible reCAPTCHA v3 badges (typically 70x60 pinned at right edge or hidden)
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
  document.querySelectorAll('input, textarea, select, [contenteditable="true"], [role="textbox"]').forEach((el, i) => {
    if (el.id === 'lp-agent-hud' || el.closest('#lp-agent-hud')) return;
    if (!isVisible(el) || el.disabled || el.readOnly) return;
    const tagRaw = el.tagName.toLowerCase();
    const isRich = el.getAttribute('contenteditable') === 'true' || (el.getAttribute('role') === 'textbox' && !['input', 'textarea'].includes(tagRaw));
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
    const opts = tag === 'select'
      ? Array.from(el.options || []).slice(0, 50).map(o => ({ value: o.value, text: (o.innerText || '').trim() }))
      : [];
    const curVal = isRich ? (el.innerText || '').trim() : String(el.value || '').trim();

    fields.push({
      selector: cssPath(el, i, 'fld'),
      tag: tag,
      type: (el.getAttribute('type') || (tag === 'textarea' ? 'textarea' : 'text')).toLowerCase(),
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || '',
      aria_label: el.getAttribute('aria-label') || '',
      label: labelTxt.trim().slice(0, 120),
      current_value: curVal.slice(0, 120),
      options: opts
    });
  });

  const buttons = [];
  document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]').forEach((el, i) => {
    if (el.closest('#lp-agent-hud') || !isVisible(el) || el.disabled) return;
    if (el.tagName.toLowerCase() === 'a' && el.getAttribute('href')) return;
    const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    if (!txt) return;
    buttons.push({
      selector: cssPath(el, i, 'btn'),
      type: (el.getAttribute('type') || 'button').toLowerCase(),
      text: txt.slice(0, 90)
    });
  });

  const links = [];
  document.querySelectorAll('a[href]').forEach((el, i) => {
    if (el.closest('#lp-agent-hud') || !isVisible(el)) return;
    const href = (el.getAttribute('href') || '').trim();
    const txt = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').replace(/\\s+/g, ' ').trim();
    if (!href || href.startsWith('#') || href.startsWith('javascript:') || href.startsWith('mailto:') || href.startsWith('tel:')) return;
    if (links.length < 130) {
      links.push({
        selector: cssPath(el, i, 'lnk'),
        href: href,
        text: txt.slice(0, 90)
      });
    }
  });

  const h1El = document.querySelector('h1');
  const bodySample = (document.body ? (document.body.innerText || '') : '').replace(/\\s+/g, ' ').slice(0, 2500);
  return {
    page_title: document.title || '',
    h1: h1El ? (h1El.innerText || '').trim().slice(0, 140) : '',
    visible_captcha_reason: visibleCaptchaReason,
    visible_text_sample: bodySample,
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


def _update_browser_hud(page: Any, title: str, detail: str, color: str = "#4f46e5") -> None:
    """Render a sleek live status pill in the top-right corner of the visible Chrome window."""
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


def _fill_react_safe(page: Any, selector: str, value: str, is_rich: bool = False) -> bool:
    """Fill standard or React/Vue/SPA controlled inputs with genuine keyboard & input events."""
    _highlight_element(page, selector)
    loc = page.locator(selector).first
    try:
        loc.click(timeout=3000)
        if is_rich:
            page.keyboard.press("Meta+A" if sys.platform == "darwin" else "Control+A")
            page.keyboard.press("Backspace")
            page.keyboard.insert_text(value)
        else:
            try:
                loc.fill("", timeout=2000)
            except Exception:
                pass
            if len(value) <= 90:
                loc.press_sequentially(value, delay=12, timeout=5000)
            else:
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
    reason: str,
    task_label: str,
    interactive: bool,
    gate_wait_seconds: int = 16,
) -> str:
    """
    Never attempt to solve or bypass a CAPTCHA/anti-bot gate.
    - In default autonomous mode (`interactive=False`): display a 16s live countdown in Chrome
      so if the user clicks it manually, automation resumes immediately; otherwise auto-advance
      to the next URL (`defer`) so the 500-URL queue never freezes!
    - In `--interactive` mode: prompt in terminal.
    """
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

    console.print(f"[yellow]⏸ {reason} on {page.url} — waiting {gate_wait_seconds}s for optional manual click before auto-advancing...[/yellow]")
    deadline = time.time() + gate_wait_seconds
    while time.time() < deadline:
        rem = max(1, int(deadline - time.time()))
        _update_browser_hud(
            page,
            task_label,
            f"Verification gate ({reason}). Click manually in {rem}s or auto-advancing to next URL...",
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
            pass
    return "defer"


def _verify_live_backlink_in_html(html_text: str, project_kit: Dict[str, Any]) -> bool:
    proj_domain = str(project_kit.get("domain_name") or "").lower().strip()
    if not proj_domain:
        return False
    low = (html_text or "").lower()
    return f"//{proj_domain}" in low or f".{proj_domain}" in low


def _navigate_resilient(page: Any, primary_url: str, fallback_url: str) -> bool:
    """Navigate with automatic fallback to `commit` and root `target_url` on slow/404 paths."""
    candidates = [primary_url]
    if fallback_url and fallback_url.rstrip("/") != primary_url.rstrip("/"):
        candidates.append(fallback_url)

    for idx, url in enumerate(candidates):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=18000)
            page.wait_for_timeout(1500)
            if resp is not None and resp.status in (404, 410, 500, 502) and idx + 1 < len(candidates):
                continue
            return True
        except Exception:
            try:
                page.goto(url, wait_until="commit", timeout=14000)
                page.wait_for_timeout(2200)
                return True
            except Exception:
                continue
    return False


def _execute_single_task_playwright(
    page: Any,
    api: AgentApiClient,
    campaign_id: str,
    task: Dict[str, Any],
    project_kit: Dict[str, Any],
    interactive: bool = False,
    confirm_before_submit: bool = False,
) -> None:
    task_id = task["task_id"]
    target_url = str(task.get("target_url") or "")
    sub_type = str(task.get("submission_type") or "Profile Creation")
    action_url = str(task.get("action_url") or target_url)

    # Upgrade legacy "Editorial / Outreach Only" tasks on the fly using expanded platform registry
    if sub_type == "Editorial / Outreach Only" and target_url:
        upgraded = detect_submission_opportunity(target_url, fetch_live=False)
        if upgraded.get("primary_type") and upgraded["primary_type"] != "Editorial / Outreach Only":
            sub_type = str(upgraded["primary_type"])
            action_url = str(upgraded.get("action_url") or target_url)

    # Skip read-only cloud viewer URLs that never accept public backlinks
    if any(ro in target_url.lower() for ro in ("acrobat.adobe.com/id/", "drive.google.com/file/", "dropbox.com/s/")):
        api.update_task(
            campaign_id,
            task_id,
            status="SKIPPED",
            notes="Read-only shared file viewer link (no public backlink submission)",
            log_line="Auto-skipped read-only document viewer URL",
        )
        console.print(f"[dim]⏭ Skipped read-only viewer URL: {target_url}[/dim]")
        return

    task_label = f"Task #{task.get('order_index')} • {task.get('domain_name')}"
    console.print(
        f"\n[bold cyan]▶ {task_label}[/bold cyan] — [bold]{action_url}[/bold] ([magenta]{sub_type}[/magenta] | DA {task.get('lp_da_display')})"
    )

    if not _navigate_resilient(page, action_url, target_url):
        api.update_task(
            campaign_id,
            task_id,
            status="FAILED",
            notes=f"Site unreachable or timed out ({action_url})",
            log_line=f"Navigation timed out on {action_url}",
        )
        console.print(f"[red]✗ Timed out loading {action_url} — moving to next URL[/red]")
        return

    clicked_signatures: Set[str] = set()
    submitted_any_form = False
    placed_project_url = False

    for step_num in range(1, 9):
        try:
            page.evaluate(COOKIE_DISMISS_JS)
        except Exception:
            pass

        _update_browser_hud(page, task_label, f"Step {step_num}/8 ({sub_type}) — Inspecting page controls...")

        try:
            snapshot = page.evaluate(DOM_EXTRACTION_JS)
            title_now = snapshot.get("page_title") or ""
        except Exception as eval_exc:
            api.update_task(campaign_id, task_id, status="FAILED", notes=f"DOM read error: {eval_exc}", log_line=str(eval_exc))
            return

        gate = detect_human_verification_gate("", page.url, title_now, dom_snapshot=snapshot)
        if gate["gated"]:
            api.update_task(
                campaign_id,
                task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=gate["reason"],
                log_line=f"Step {step_num}: {gate['reason']}",
            )
            outcome = _wait_or_prompt_on_gate(page, gate["reason"], task_label, interactive=interactive)
            if outcome == "defer":
                console.print(f"[yellow]⏭ Deferred #{task.get('order_index')} ({gate['reason']}) -> advancing to next URL[/yellow]")
                return
            if outcome == "skip":
                api.update_task(campaign_id, task_id, status="SKIPPED", notes="Skipped at verification gate", log_line="Skipped by user")
                return
            if outcome == "done":
                api.update_task(campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Submitted manually", log_line="Marked submitted by user")
                return
            try:
                snapshot = page.evaluate(DOM_EXTRACTION_JS)
            except Exception:
                return

        # Check if backlink is already live on current page!
        try:
            if submitted_any_form and _verify_live_backlink_in_html(page.content(), project_kit):
                _update_browser_hud(page, task_label, "✓ Live backlink verified!", color="#22c55e")
                api.update_task(
                    campaign_id,
                    task_id,
                    status="LIVE_VERIFIED",
                    submitted_backlink_url=page.url,
                    notes=f"Live backlink verified on {page.url}",
                    log_line=f"Verified live link to {project_kit.get('project_url')} on {page.url}",
                )
                console.print(f"[bold green]✓ LIVE VERIFIED:[/bold green] {page.url}")
                return
        except Exception:
            pass

        plan = plan_form_actions(
            snapshot,
            project_kit=project_kit,
            submission_type=sub_type,
            already_registered=submitted_any_form and not placed_project_url,
            clicked_signatures=clicked_signatures,
        )

        mode = plan.get("mode")

        if mode == "NEEDS_USER_FILE":
            api.update_task(
                campaign_id,
                task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=plan["reason"],
                log_line=plan["reason"],
            )
            console.print(f"[yellow]⏭ #{task.get('order_index')} requires media file upload — marked NEEDS_USER_ACTION & advancing[/yellow]")
            return

        if mode in ("CLICK_LINK", "CLICK_ELEMENT"):
            target_info = plan.get("target") or {}
            sig = target_info.get("sig") or f"sel:{plan.get('nav_selector')}"
            clicked_signatures.add(sig)
            label_desc = target_info.get("label") or plan.get("nav_href") or "CTA"
            _update_browser_hud(page, task_label, f"Step {step_num}: Clicking '{label_desc}'...")
            api.update_task(
                campaign_id,
                task_id,
                status="RUNNING",
                log_line=f"Step {step_num}: Clicking '{label_desc}'",
            )
            console.print(f"  [cyan]↳ Step {step_num}:[/cyan] Clicking [bold]{label_desc}[/bold]")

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
                page.wait_for_timeout(1800)
                continue
            break

        if mode == "FILL_AND_SUBMIT":
            filled_purposes = []
            last_filled_sel = ""
            for item in plan["fills"]:
                sel = item["selector"]
                act = item["action"]
                val = item["value"]
                purpose = item["purpose"]
                _update_browser_hud(page, task_label, f"Step {step_num}: Filling {purpose}...")
                try:
                    if act == "fill":
                        if _fill_react_safe(page, sel, val, is_rich=False):
                            filled_purposes.append(purpose)
                            last_filled_sel = sel
                    elif act == "fill_rich":
                        if _fill_react_safe(page, sel, val, is_rich=True):
                            filled_purposes.append(purpose)
                            last_filled_sel = sel
                    elif act == "select":
                        _highlight_element(page, sel)
                        page.locator(sel).first.select_option(val, timeout=3500)
                        filled_purposes.append(purpose)
                    elif act == "check":
                        _highlight_element(page, sel)
                        page.locator(sel).first.check(timeout=3000)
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

            console.print(f"  [green]↳ Step {step_num}:[/green] Auto-filled [bold]{', '.join(filled_purposes)}[/bold]")
            api.update_task(
                campaign_id,
                task_id,
                status="RUNNING",
                log_line=f"Step {step_num}: Auto-filled {', '.join(filled_purposes)} on {page.url}",
            )

            if confirm_before_submit and sys.stdin.isatty():
                ans = input("Submit pre-filled form? ([Enter]=yes / s=skip): ").strip().lower()
                if ans in ("s", "skip"):
                    api.update_task(campaign_id, task_id, status="SKIPPED", notes="Skipped before submit", log_line="Skipped by user")
                    return

            sub_sel = plan.get("submit_selector")
            url_before = page.url
            if sub_sel:
                try:
                    _highlight_element(page, sub_sel)
                    _update_browser_hud(page, task_label, f"Step {step_num}: Submitting form...")
                    page.locator(sub_sel).first.click(timeout=5500)
                    submitted_any_form = True
                    clicked_signatures.add(f"submitted:{sub_sel}:{url_before}")
                except Exception:
                    if last_filled_sel:
                        try:
                            page.locator(last_filled_sel).first.press("Enter", timeout=3000)
                            submitted_any_form = True
                        except Exception:
                            pass
            elif last_filled_sel:
                try:
                    page.locator(last_filled_sel).first.press("Enter", timeout=3000)
                    submitted_any_form = True
                except Exception:
                    pass

            page.wait_for_timeout(2600)

            # Check if link is live immediately after submission
            try:
                if _verify_live_backlink_in_html(page.content(), project_kit):
                    _update_browser_hud(page, task_label, "✓ Live backlink verified!", color="#22c55e")
                    api.update_task(
                        campaign_id,
                        task_id,
                        status="LIVE_VERIFIED",
                        submitted_backlink_url=page.url,
                        notes=f"Live backlink verified on {page.url}",
                        log_line=f"Verified live link to {project_kit.get('project_url')} on {page.url}",
                    )
                    console.print(f"[bold green]✓ LIVE VERIFIED:[/bold green] {page.url}")
                    return
            except Exception:
                pass

            if submitted_any_form and placed_project_url:
                _update_browser_hud(page, task_label, "✓ Backlink form submitted!", color="#22c55e")
                api.update_task(
                    campaign_id,
                    task_id,
                    status="SUBMITTED",
                    submitted_backlink_url=page.url,
                    notes="Form submitted with target website URL (pending moderation or profile review)",
                    log_line=f"Submitted {sub_type} form with target URL at {page.url}",
                )
                console.print(f"[bold green]✓ SUBMITTED WITH URL:[/bold green] {page.url}")
                return

            # Otherwise continue loop (multi-step wizard Step 2/3 or post-signup Profile Settings!)
            continue

        break

    # End of multi-step loop — record clean non-blocking result and continue to next URL!
    if submitted_any_form:
        api.update_task(
            campaign_id,
            task_id,
            status="SUBMITTED",
            submitted_backlink_url=page.url,
            notes="Signup/submission steps executed (check campaign email if activation link is required)",
            log_line=f"Completed automated signup/form steps at {page.url}",
        )
        console.print(f"[green]✓ SUBMITTED (Signup / Check Email):[/green] {page.url}")
    else:
        api.update_task(
            campaign_id,
            task_id,
            status="NEEDS_USER_ACTION",
            submitted_backlink_url=page.url,
            notes=f"No open public submission form detected on {task.get('domain_name')} (login-walled or outreach-only)",
            log_line=f"Auto-deferred {page.url} (no open public form)",
        )
        console.print(f"[yellow]⏭ Deferred #{task.get('order_index')} ({task.get('domain_name')}: no open form) -> moving to next URL[/yellow]")


def _run_assisted_system_browser_loop(
    api: AgentApiClient,
    campaign_id: str,
    worker_id: str,
) -> None:
    """Fallback only when Playwright package itself is missing."""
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
    headless: bool = False,
    skip_gated: bool = True,
    interactive: bool = False,
    confirm_before_submit: bool = False,
    profile_dir: str = "./data/agent_browser_profile",
) -> None:
    """Entry point for `./dataengine agent run [--campaign <ID>] [--server <URL>]`."""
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
                    "  2. Upload your CSV & filter High-Quality URLs (DA > 40, PA > 40, Spam < 10%)\n"
                    "  3. Click [bold green]🤖 Start Backlink Agent[/bold green]\n"
                    "  4. Enter your Project Website URL & click [bold green]🚀 Queue Filtered URLs & Generate Agent Command[/bold green]\n"
                    "  5. Phir terminal mein yeh exact command run karein:\n"
                    f"     [bold cyan]./dataengine agent run --server {server_url}[/bold cyan]",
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
    summary = camp.get("summary") or {}
    console.print(
        Panel(
            f"[bold green]RizeMetrics Fully Automated Chrome Backlink Agent[/bold green]\n"
            f"[white]Campaign ID:[/white] [cyan]{campaign_id}[/cyan]\n"
            f"[white]Project Website:[/white] [bold]{camp.get('project_url')}[/bold] ({camp.get('brand_name')})\n"
            f"[white]Queue Status:[/white] {summary.get('pending', 0)} Pending / {summary.get('total', 0)} Total URLs\n"
            f"[white]Mode:[/white] {'Interactive Pause' if interactive else '100% Autonomous Unattended Queue'}",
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
    with sync_playwright() as pw:
        launch_kwargs: Dict[str, Any] = {
            "user_data_dir": profile_dir,
            "headless": headless,
            "viewport": {"width": 1320, "height": 860},
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        context = None
        if detected_chrome_bin:
            try:
                context = pw.chromium.launch_persistent_context(
                    executable_path=detected_chrome_bin,
                    **launch_kwargs,
                )
            except Exception:
                context = None
        if context is None:
            try:
                context = pw.chromium.launch_persistent_context(**launch_kwargs)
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

                _execute_single_task_playwright(
                    page=page,
                    api=api,
                    campaign_id=campaign_id,
                    task=claim["task"],
                    project_kit=claim.get("project_kit") or {},
                    interactive=interactive and not skip_gated,
                    confirm_before_submit=confirm_before_submit,
                )
                time.sleep(0.8)
        finally:
            context.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="RizeMetrics Autonomous Chrome Backlink Agent")
    parser.add_argument("--campaign", default="latest", help="Campaign ID (defaults to 'latest')")
    parser.add_argument("--server", default="https://rizemetricstool.com", help="Dashboard server URL")
    parser.add_argument("--headless", action="store_true", help="Run headless")
    parser.add_argument("--interactive", action="store_true", help="Wait for terminal Enter on gated sites instead of auto-advancing")
    parser.add_argument("--confirm-before-submit", action="store_true", help="Pause before final Submit click")
    args = parser.parse_args()

    run_local_browser_agent(
        campaign_id=args.campaign,
        server_url=args.server,
        headless=args.headless,
        interactive=args.interactive,
        confirm_before_submit=args.confirm_before_submit,
    )
