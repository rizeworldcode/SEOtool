"""
LinkPilot AI — Local Desktop Visible-Chrome Backlink Submission Agent Runner.
app/agent/runner.py

Executes Option 1 workflow:
  - Connects to the Web Dashboard server (`--server https://rizemetricstool.com` or `http://127.0.0.1:8501`)
  - Claims pending tasks from a Campaign Queue one by one until queue is empty
  - Opens a real visible Chromium browser on the user's Mac/PC (Playwright persistent context)
  - Follows multi-step playbooks per submission type (Navigate -> Fill -> Submit -> Profile URL -> Verify)
  - Strictly pauses (`NEEDS_USER_ACTION`) whenever ANY CAPTCHA, Turnstile, anti-bot gate, or OTP
    appears so the user can complete it directly in the visible browser window (never bypasses gates)
  - Syncs live status, step logs, and created backlink URLs back to the Web Dashboard & MongoDB
"""

from __future__ import annotations

import importlib
import os
import sys
import time
import webbrowser
from typing import Any, Dict, Optional
from urllib.parse import urljoin

import httpx
from rich.console import Console
from rich.panel import Panel

from app.agent.dom_planner import detect_human_verification_gate, plan_form_actions

console = Console()

DOM_EXTRACTION_JS = """
() => {
  function cssPath(el, idx, prefix) {
    if (el.id && /^[a-zA-Z][a-zA-Z0-9_\\-:.]*$/.test(el.id)) {
      return '#' + CSS.escape(el.id);
    }
    el.setAttribute('data-lp-agent-id', prefix + '_' + idx);
    return `[data-lp-agent-id="${prefix}_${idx}"]`;
  }
  function isVisible(el) {
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 2 && rect.height > 2 && style.visibility !== 'hidden' && style.display !== 'none';
  }
  const fields = [];
  document.querySelectorAll('input, textarea, select').forEach((el, i) => {
    if (!isVisible(el) || el.disabled || el.readOnly) return;
    let labelTxt = '';
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) labelTxt = lbl.innerText || '';
    }
    if (!labelTxt && el.closest('label')) {
      labelTxt = el.closest('label').innerText || '';
    }
    const opts = el.tagName.toLowerCase() === 'select'
      ? Array.from(el.options || []).slice(0, 40).map(o => ({ value: o.value, text: (o.innerText || '').trim() }))
      : [];
    fields.push({
      selector: cssPath(el, i, 'fld'),
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute('type') || 'text').toLowerCase(),
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || '',
      aria_label: el.getAttribute('aria-label') || '',
      label: labelTxt.trim().slice(0, 120),
      options: opts
    });
  });

  const buttons = [];
  document.querySelectorAll('button, input[type="submit"], input[type="button"]').forEach((el, i) => {
    if (!isVisible(el) || el.disabled) return;
    const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
    buttons.push({
      selector: cssPath(el, i, 'btn'),
      type: (el.getAttribute('type') || 'button').toLowerCase(),
      text: txt.slice(0, 80)
    });
  });

  const links = [];
  document.querySelectorAll('a[href]').forEach((el, i) => {
    if (!isVisible(el)) return;
    const href = el.getAttribute('href') || '';
    const txt = (el.innerText || el.getAttribute('aria-label') || '').trim();
    if (!href || href.startsWith('#') || href.startsWith('javascript:')) return;
    if (links.length < 80) {
      links.push({
        selector: cssPath(el, i, 'lnk'),
        href: href,
        text: txt.slice(0, 90)
      });
    }
  });

  const h1El = document.querySelector('h1');
  return {
    page_title: document.title || '',
    h1: h1El ? (h1El.innerText || '').trim().slice(0, 140) : '',
    fields: fields,
    buttons: buttons,
    links: links
  };
}
"""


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


def _prompt_human_action(reason: str, current_url: str, skip_gated: bool) -> str:
    """
    Pause execution when a CAPTCHA, anti-bot challenge, OTP, or manual review step is needed.
    Returns 'continue' or 'skip' or 'done'.
    """
    if skip_gated or not sys.stdin.isatty():
        return "skip_keep_queued"

    console.print(
        Panel(
            f"[bold yellow]Human Action Needed in Visible Chrome[/bold yellow]\n"
            f"[white]Reason:[/white] {reason}\n"
            f"[white]Page:[/white] [cyan]{current_url}[/cyan]\n\n"
            f"• Complete the step directly in the open Chrome window, then press [bold green][Enter][/bold green] to let the agent continue.\n"
            f"• Type [bold cyan]done[/bold cyan] + Enter if you already finished submitting this backlink manually.\n"
            f"• Type [bold red]s[/bold red] + Enter to skip this URL and move to the next site.",
            border_style="yellow",
        )
    )
    ans = input("Action ([Enter]=continue / done=mark submitted / s=skip): ").strip().lower()
    if ans in ("s", "skip"):
        return "skip"
    if ans in ("d", "done", "submitted"):
        return "done"
    return "continue"


def _verify_live_backlink_in_html(html_text: str, project_kit: Dict[str, Any]) -> bool:
    proj_domain = str(project_kit.get("domain_name") or "").lower().strip()
    if not proj_domain:
        return False
    low = (html_text or "").lower()
    return f"//{proj_domain}" in low or f".{proj_domain}" in low


def _execute_single_task_playwright(
    page: Any,
    api: AgentApiClient,
    campaign_id: str,
    task: Dict[str, Any],
    project_kit: Dict[str, Any],
    skip_gated: bool = False,
    confirm_before_submit: bool = False,
) -> None:
    task_id = task["task_id"]
    sub_type = task.get("submission_type") or "Profile Creation"
    start_url = task.get("action_url") or task.get("target_url")

    console.print(f"\n[bold cyan]▶ Task #{task.get('order_index')}:[/bold cyan] [bold]{start_url}[/bold] ([magenta]{sub_type}[/magenta] | DA {task.get('lp_da_display')})")

    try:
        page.goto(start_url, wait_until="domcontentloaded", timeout=22000)
        page.wait_for_timeout(1200)
    except Exception as nav_exc:
        api.update_task(
            campaign_id,
            task_id,
            status="FAILED",
            notes=f"Navigation error: {nav_exc}",
            log_line=f"Failed to load {start_url}: {nav_exc}",
        )
        console.print(f"[red]✗ Could not load {start_url}: {nav_exc}[/red]")
        return

    submitted_any_form = False
    placed_project_url = False

    for step_num in range(1, 5):
        html_now = ""
        title_now = ""
        try:
            html_now = page.content()
            title_now = page.title()
        except Exception:
            pass

        gate = detect_human_verification_gate(html_now, page.url, title_now)
        if gate["gated"]:
            api.update_task(
                campaign_id,
                task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=gate["reason"],
                log_line=f"Paused at step {step_num}: {gate['reason']}",
            )
            choice = _prompt_human_action(gate["reason"], page.url, skip_gated=skip_gated)
            if choice == "skip_keep_queued":
                console.print(f"[yellow]⏸ Left in NEEDS_USER_ACTION queue: {gate['reason']}[/yellow]")
                return
            if choice == "skip":
                api.update_task(campaign_id, task_id, status="SKIPPED", notes="Skipped by user at verification gate", log_line="Skipped by user")
                return
            if choice == "done":
                api.update_task(campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Completed with manual user assist", log_line="Marked submitted by user")
                return
            # Re-read DOM after human cleared gate
            page.wait_for_timeout(1000)
            html_now = page.content()

        try:
            snapshot = page.evaluate(DOM_EXTRACTION_JS)
        except Exception as eval_exc:
            api.update_task(campaign_id, task_id, status="FAILED", notes=f"DOM read error: {eval_exc}", log_line=str(eval_exc))
            return

        plan = plan_form_actions(
            snapshot,
            project_kit=project_kit,
            submission_type=sub_type,
            already_registered=submitted_any_form and not placed_project_url,
        )

        if plan["mode"] == "NEEDS_USER_FILE":
            api.update_task(
                campaign_id,
                task_id,
                status="NEEDS_USER_ACTION",
                submitted_backlink_url=page.url,
                notes=plan["reason"],
                log_line=plan["reason"],
            )
            choice = _prompt_human_action(plan["reason"], page.url, skip_gated=skip_gated)
            if choice == "done":
                api.update_task(campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Media uploaded & submitted by user", log_line="Completed media upload")
            elif choice == "skip":
                api.update_task(campaign_id, task_id, status="SKIPPED", notes="Skipped media upload", log_line="Skipped media upload")
            return

        if plan["mode"] == "CLICK_LINK":
            target_href = urljoin(page.url, plan.get("nav_href") or "")
            api.update_task(
                campaign_id,
                task_id,
                status="RUNNING",
                log_line=f"Step {step_num}: Navigating to submission/signup page {target_href}",
            )
            try:
                if plan.get("nav_selector"):
                    page.click(plan["nav_selector"], timeout=5000)
                elif target_href:
                    page.goto(target_href, wait_until="domcontentloaded", timeout=18000)
                page.wait_for_timeout(1400)
                continue
            except Exception:
                if target_href:
                    try:
                        page.goto(target_href, wait_until="domcontentloaded", timeout=18000)
                        page.wait_for_timeout(1200)
                        continue
                    except Exception:
                        pass
            break

        if plan["mode"] == "FILL_AND_SUBMIT":
            filled_purposes = []
            for item in plan["fills"]:
                sel = item["selector"]
                act = item["action"]
                val = item["value"]
                try:
                    if act == "fill":
                        page.fill(sel, val, timeout=4000)
                    elif act == "select":
                        page.select_option(sel, val, timeout=4000)
                    elif act == "check":
                        page.check(sel, timeout=4000)
                    elif act == "upload":
                        page.set_input_files(sel, val, timeout=5000)
                    filled_purposes.append(item["purpose"])
                    if item["purpose"] == "project_url":
                        placed_project_url = True
                except Exception:
                    continue

            api.update_task(
                campaign_id,
                task_id,
                status="RUNNING",
                log_line=f"Step {step_num}: Filled {', '.join(filled_purposes) or 'fields'} on {page.url}",
            )

            if confirm_before_submit and sys.stdin.isatty():
                choice = _prompt_human_action("Review pre-filled form before submitting", page.url, skip_gated=False)
                if choice == "skip":
                    api.update_task(campaign_id, task_id, status="SKIPPED", notes="Skipped before submit", log_line="User skipped before submit")
                    return
                if choice == "done":
                    api.update_task(campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Submitted manually after auto-fill", log_line="Submitted by user")
                    return

            if plan.get("submit_selector") and filled_purposes:
                try:
                    page.click(plan["submit_selector"], timeout=6000)
                    page.wait_for_timeout(2400)
                    submitted_any_form = True
                except Exception:
                    pass

            # Check if link is already live on resulting page
            try:
                after_html = page.content()
                if _verify_live_backlink_in_html(after_html, project_kit):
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

            # If we submitted a form with the project URL (e.g., Directory, Blog Comment, Business Listing, Guest Pitch), finish!
            if submitted_any_form and placed_project_url:
                api.update_task(
                    campaign_id,
                    task_id,
                    status="SUBMITTED",
                    submitted_backlink_url=page.url,
                    notes="Form submitted with target URL (pending moderation or profile activation)",
                    log_line=f"Submitted {sub_type} form with target URL at {page.url}",
                )
                console.print(f"[green]✓ SUBMITTED:[/green] {page.url}")
                return
            continue

        break

    # Final check if we submitted signup or need user completion in visible Chrome
    if submitted_any_form:
        api.update_task(
            campaign_id,
            task_id,
            status="SUBMITTED",
            submitted_backlink_url=page.url,
            notes="Account/form submitted — check email inbox if verification is required",
            log_line=f"Completed automated steps at {page.url}",
        )
        console.print(f"[green]✓ SUBMITTED (Check Email / Profile):[/green] {page.url}")
    else:
        api.update_task(
            campaign_id,
            task_id,
            status="NEEDS_USER_ACTION",
            submitted_backlink_url=page.url,
            notes=f"Custom {sub_type} layout — complete submission in open browser or mark done",
            log_line=f"No standard auto-fillable form on {page.url}; queued for manual assist",
        )
        choice = _prompt_human_action(
            f"Custom {sub_type} layout without standard form inputs — you can submit manually in Chrome now",
            page.url,
            skip_gated=skip_gated,
        )
        if choice == "done":
            api.update_task(campaign_id, task_id, status="SUBMITTED", submitted_backlink_url=page.url, notes="Submitted manually in Chrome", log_line="Marked submitted by user")
        elif choice == "skip":
            api.update_task(campaign_id, task_id, status="SKIPPED", notes="Skipped custom layout", log_line="Skipped by user")


def _run_assisted_system_browser_loop(
    api: AgentApiClient,
    campaign_id: str,
    worker_id: str,
) -> None:
    """Zero-dependency fallback opening each URL in the default desktop browser when Playwright isn't installed yet."""
    while True:
        claim = api.claim_next_task(campaign_id, worker_id=worker_id)
        if claim.get("status") != "OK" or not claim.get("task"):
            console.print("[bold green]All pending tasks in this campaign have been processed![/bold green]")
            break
        task = claim["task"]
        kit = claim.get("project_kit") or {}
        url = task.get("action_url") or task.get("target_url")
        console.print(
            Panel(
                f"[bold cyan]Opening in Default Browser:[/bold cyan] {url}\n"
                f"[white]Type:[/white] {task.get('submission_type')} | [white]Target URL:[/white] {kit.get('project_url')}\n"
                f"[white]Brand:[/white] {kit.get('brand_name')} | [white]Email:[/white] {kit.get('contact_email')}\n"
                f"[white]Bio:[/white] {kit.get('short_bio')}",
                title=f"Task #{task.get('order_index')}",
            )
        )
        webbrowser.open(url)
        if not sys.stdin.isatty():
            api.update_task(campaign_id, task["task_id"], status="NEEDS_USER_ACTION", submitted_backlink_url=url, notes="Opened in browser")
            break
        ans = input("Enter created backlink URL (or [Enter]=mark submitted, 's'=skip): ").strip()
        if ans.lower() in ("s", "skip"):
            api.update_task(campaign_id, task["task_id"], status="SKIPPED", notes="Skipped in assisted mode", log_line="Skipped by user")
        else:
            proof_url = ans if ans.startswith("http") else url
            api.update_task(campaign_id, task["task_id"], status="SUBMITTED", submitted_backlink_url=proof_url, notes="Submitted via desktop browser", log_line=f"Submitted: {proof_url}")


def run_local_browser_agent(
    campaign_id: str = "latest",
    server_url: str = "https://rizemetricstool.com",
    headless: bool = False,
    skip_gated: bool = False,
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
            f"[bold green]RizeMetrics Local Chrome Backlink Agent[/bold green]\n"
            f"[white]Campaign ID:[/white] [cyan]{campaign_id}[/cyan]\n"
            f"[white]Project Website:[/white] [bold]{camp.get('project_url')}[/bold] ({camp.get('brand_name')})\n"
            f"[white]Queue Status:[/white] {summary.get('pending', 0)} Pending / {summary.get('total', 0)} Total URLs\n"
            f"[white]Server Sync:[/white] {server_url}",
            border_style="green",
        )
    )

    try:
        pw_sync_mod = importlib.import_module("playwright.sync_api")
        sync_playwright = getattr(pw_sync_mod, "sync_playwright")
    except (ImportError, AttributeError):
        console.print(
            "[yellow]Playwright is not installed yet in .venv. Install full automated Chrome control anytime with:[/yellow]\n"
            "  [bold cyan]./.venv/bin/pip install -r requirements-agent.txt && ./.venv/bin/python -m playwright install chromium[/bold cyan]\n"
            "[green]Switching to Assisted Desktop Browser Mode so you can start immediately...[/green]"
        )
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
                console.print(
                    f"[yellow]Playwright browser binary not downloaded yet ({launch_err}).[/yellow]\n"
                    "Run once: [bold cyan]./.venv/bin/python -m playwright install chromium[/bold cyan]\n"
                    "[green]Switching to Assisted Desktop Browser Mode...[/green]"
                )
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
                            f"[bold green]Campaign Queue Finished![/bold green]\n"
                            f"Submitted / Live Verified: [bold green]{fsum.get('completed_total', 0)}[/bold green] | "
                            f"Needs User Action: [bold yellow]{fsum.get('needs_user_action', 0)}[/bold yellow] | "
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
                    skip_gated=skip_gated,
                    confirm_before_submit=confirm_before_submit,
                )
                time.sleep(1.0)
        finally:
            context.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="RizeMetrics Local Chrome Backlink Submission Agent")
    parser.add_argument("--campaign", required=True, help="Campaign ID from Web Dashboard")
    parser.add_argument("--server", default="http://127.0.0.1:8501", help="Dashboard server base URL")
    parser.add_argument("--headless", action="store_true", help="Run Chromium headless (default is visible Chrome)")
    parser.add_argument("--skip-gated", action="store_true", help="Auto-defer CAPTCHA/OTP gated sites to NEEDS_USER_ACTION without waiting")
    parser.add_argument("--confirm-before-submit", action="store_true", help="Pause for user confirmation before clicking final Submit button")
    args = parser.parse_args()

    run_local_browser_agent(
        campaign_id=args.campaign,
        server_url=args.server,
        headless=args.headless,
        skip_gated=args.skip_gated,
        confirm_before_submit=args.confirm_before_submit,
    )
