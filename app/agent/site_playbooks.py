"""
LinkPilot AI — Per-Site Auth Playbook & Credential Vault.
app/agent/site_playbooks.py

Learns and persists winning automation paths per domain so once an auth route,
dashboard/profile URL, platform family, or working password succeeds for a site,
future runs jump straight there instead of re-guessing landing page links.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_PLAYBOOK_PATH = "./data/agent_site_playbooks.json"
_PLAYBOOK_LOCK = threading.Lock()


def _normalize_domain(domain_or_url: str) -> str:
    raw = str(domain_or_url or "").strip().lower()
    if "://" in raw:
        raw = raw.split("://", 1)[1]
    raw = raw.split("/", 1)[0].split(":", 1)[0]
    if raw.startswith("www."):
        raw = raw[4:]
    return raw


def load_playbooks(playbook_path: str = DEFAULT_PLAYBOOK_PATH) -> Dict[str, Dict[str, Any]]:
    """Load persisted per-domain playbooks safely."""
    p = Path(playbook_path)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_playbooks(data: Dict[str, Dict[str, Any]], playbook_path: str = DEFAULT_PLAYBOOK_PATH) -> None:
    p = Path(playbook_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass


def get_site_playbook(
    domain_or_url: str,
    playbook_path: str = DEFAULT_PLAYBOOK_PATH,
) -> Dict[str, Any]:
    """Return learned playbook dictionary for a domain (or empty dict)."""
    dom = _normalize_domain(domain_or_url)
    if not dom:
        return {}
    with _PLAYBOOK_LOCK:
        store = load_playbooks(playbook_path)
        entry = store.get(dom)
        return dict(entry) if isinstance(entry, dict) else {}


def get_verified_password(
    domain_or_url: str,
    email: str,
    playbook_path: str = DEFAULT_PLAYBOOK_PATH,
) -> Optional[str]:
    """Look up a previously verified password for `(domain, email)` if saved."""
    em = str(email or "").strip().lower()
    if not em:
        return None
    entry = get_site_playbook(domain_or_url, playbook_path=playbook_path)
    creds = entry.get("credentials") or {}
    if isinstance(creds, dict):
        pwd = creds.get(em)
        return str(pwd) if pwd else None
    return None


def record_site_playbook(
    domain_or_url: str,
    *,
    platform_family: Optional[str] = None,
    auth_url: Optional[str] = None,
    profile_or_submit_url: Optional[str] = None,
    verified_email: Optional[str] = None,
    verified_password: Optional[str] = None,
    last_status: Optional[str] = None,
    succeeded: bool = False,
    playbook_path: str = DEFAULT_PLAYBOOK_PATH,
) -> Dict[str, Any]:
    """
    Merge new learned routes/platform/verified credentials into the domain's playbook.
    Only stores passwords when explicitly marked `verified_password` after confirmed auth.
    """
    dom = _normalize_domain(domain_or_url)
    if not dom:
        return {}

    with _PLAYBOOK_LOCK:
        store = load_playbooks(playbook_path)
        entry: Dict[str, Any] = dict(store.get(dom) or {"domain": dom})

        if platform_family and platform_family != "generic":
            entry["platform_family"] = platform_family
        elif "platform_family" not in entry:
            entry["platform_family"] = platform_family or "generic"

        if auth_url and str(auth_url).startswith(("http://", "https://")):
            entry["auth_url"] = str(auth_url)

        if profile_or_submit_url and str(profile_or_submit_url).startswith(("http://", "https://")):
            entry["profile_or_submit_url"] = str(profile_or_submit_url)

        if verified_email and verified_password and verified_password != "********":
            creds = dict(entry.get("credentials") or {})
            creds[str(verified_email).strip().lower()] = str(verified_password)
            entry["credentials"] = creds

        if last_status:
            entry["last_status"] = last_status

        if succeeded:
            entry["success_count"] = int(entry.get("success_count") or 0) + 1
        elif "success_count" not in entry:
            entry["success_count"] = 0

        entry["updated_at"] = datetime.now(timezone.utc).isoformat()
        store[dom] = entry
        _save_playbooks(store, playbook_path=playbook_path)
        return dict(entry)
