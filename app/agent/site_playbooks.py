"""
LinkPilot AI — Per-Site Auth Playbook & Encrypted Credential Vault.
app/agent/site_playbooks.py

Learns and persists winning automation paths per domain so once an auth route,
dashboard/profile URL, platform family, or working password succeeds for a site,
future runs jump straight there instead of re-guessing landing page links.

Passwords are encrypted with AES-256-GCM (`app.security.crypto`) and stored in a
separate vault file (`agent_credential_vault.json`) referenced by `vault_secret_ref`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.security.crypto import (
    ENCRYPTED_PREFIX,
    decrypt_vault_value,
    encrypt_vault_value,
    validate_master_key,
)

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


def _vault_path_for(playbook_path: str) -> Path:
    pb = Path(playbook_path)
    return pb.parent / "agent_credential_vault.json"


def _make_vault_ref(domain: str, email: str) -> str:
    digest = hashlib.sha256(f"{domain}:{email}".encode("utf-8")).hexdigest()[:12]
    return f"vault:pb:{domain}:{digest}"


def _load_json_dict(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_json_dict(data: Dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


def load_playbooks(playbook_path: str = DEFAULT_PLAYBOOK_PATH) -> Dict[str, Dict[str, Any]]:
    """Load persisted per-domain playbooks safely."""
    data = _load_json_dict(Path(playbook_path))
    return data


def _save_playbooks(data: Dict[str, Dict[str, Any]], playbook_path: str = DEFAULT_PLAYBOOK_PATH) -> None:
    _save_json_dict(data, Path(playbook_path))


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
    """
    Look up and decrypt a previously verified password for `(domain, email)` if saved.
    Checks encrypted `credential_refs` vault first, with backward-compatible fallback
    for unmigrated legacy entries.
    """
    dom = _normalize_domain(domain_or_url)
    em = str(email or "").strip().lower()
    if not dom or not em:
        return None
    with _PLAYBOOK_LOCK:
        store = load_playbooks(playbook_path)
        entry = store.get(dom)
        if not isinstance(entry, dict):
            return None

        refs = entry.get("credential_refs") or {}
        if isinstance(refs, dict) and refs.get(em):
            vault_ref = str(refs[em])
            vault_data = _load_json_dict(_vault_path_for(playbook_path))
            enc_val = vault_data.get(vault_ref)
            if isinstance(enc_val, str) and enc_val:
                return decrypt_vault_value(enc_val)

        # Backward compatibility for unmigrated legacy `credentials` map
        creds = entry.get("credentials") or {}
        if isinstance(creds, dict) and creds.get(em):
            raw_pwd = str(creds[em])
            if raw_pwd.startswith(ENCRYPTED_PREFIX):
                return decrypt_vault_value(raw_pwd)
            return raw_pwd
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
    field_hints: Optional[Dict[str, List[str]]] = None,
    verification_rules: Optional[List[str]] = None,
    nav_steps: Optional[List[Dict[str, str]]] = None,
    blocked_selectors: Optional[List[str]] = None,
    playbook_path: str = DEFAULT_PLAYBOOK_PATH,
) -> Dict[str, Any]:
    """
    Merge new learned routes/platform/verified credential references into the domain's playbook.
    Passwords are encrypted with AES-256-GCM before storage and never persisted in plaintext.
    Maintains version, freshness, confidence, and bounded rollback history.
    """
    dom = _normalize_domain(domain_or_url)
    if not dom:
        return {}

    em = str(verified_email or "").strip().lower()
    pwd_plain = str(verified_password or "")
    encrypted_val = ""
    vault_ref = ""
    if em and pwd_plain and pwd_plain != "********":
        # Encrypt before acquiring/modifying store; fails safely if master key is invalid
        encrypted_val = encrypt_vault_value(pwd_plain)
        vault_ref = _make_vault_ref(dom, em)

    with _PLAYBOOK_LOCK:
        store = load_playbooks(playbook_path)
        existing = store.get(dom)
        entry: Dict[str, Any] = dict(existing or {"domain": dom})

        if existing and (
            (auth_url and auth_url != existing.get("auth_url"))
            or (profile_or_submit_url and profile_or_submit_url != existing.get("profile_or_submit_url"))
        ):
            history = list(entry.get("history") or [])
            history.append({
                "version": int(existing.get("version") or 1),
                "platform_family": existing.get("platform_family", "generic"),
                "auth_url": existing.get("auth_url"),
                "profile_or_submit_url": existing.get("profile_or_submit_url"),
                "updated_at": existing.get("updated_at"),
            })
            entry["history"] = history[-5:]

        if platform_family and platform_family != "generic":
            entry["platform_family"] = platform_family
        elif "platform_family" not in entry:
            entry["platform_family"] = platform_family or "generic"

        if auth_url and str(auth_url).startswith(("http://", "https://")):
            entry["auth_url"] = str(auth_url)

        if profile_or_submit_url and str(profile_or_submit_url).startswith(("http://", "https://")):
            entry["profile_or_submit_url"] = str(profile_or_submit_url)

        if isinstance(field_hints, dict) and field_hints:
            merged_hints = dict(entry.get("field_hints") or {})
            for k, v in field_hints.items():
                if isinstance(v, list):
                    merged_hints[str(k)] = [str(s)[:120] for s in v[:5]]
            entry["field_hints"] = merged_hints

        if isinstance(verification_rules, list) and verification_rules:
            entry["verification_rules"] = [str(r)[:64] for r in verification_rules[:8]]

        if isinstance(nav_steps, list) and nav_steps:
            clean_steps: List[Dict[str, str]] = []
            for st in nav_steps[:10]:
                if not isinstance(st, dict):
                    continue
                clean_steps.append({
                    "kind": str(st.get("kind") or "click")[:20],
                    "label": str(st.get("label") or "")[:80],
                    "selector": str(st.get("selector") or "")[:120],
                    "url": str(st.get("url") or "")[:200],
                })
            if clean_steps:
                entry["nav_steps"] = clean_steps

        if isinstance(blocked_selectors, list) and blocked_selectors:
            existing_blocked = list(entry.get("blocked_selectors") or [])
            for bsel in blocked_selectors:
                bs = str(bsel or "").strip()[:120]
                if bs and bs not in existing_blocked:
                    existing_blocked.append(bs)
            entry["blocked_selectors"] = existing_blocked[-15:]

        if vault_ref and encrypted_val:
            v_path = _vault_path_for(playbook_path)
            vault_data = _load_json_dict(v_path)
            vault_data[vault_ref] = encrypted_val
            _save_json_dict(vault_data, v_path)

            refs = dict(entry.get("credential_refs") or {})
            refs[em] = vault_ref
            entry["credential_refs"] = refs
            entry["vault_secret_ref"] = vault_ref

            # Remove any legacy plaintext entry for this email once encrypted
            legacy_creds = dict(entry.get("credentials") or {})
            if em in legacy_creds:
                legacy_creds.pop(em, None)
                if legacy_creds:
                    entry["credentials"] = legacy_creds
                else:
                    entry.pop("credentials", None)

        if last_status:
            entry["last_status"] = last_status

        if succeeded:
            entry["success_count"] = int(entry.get("success_count") or 0) + 1
            entry["last_verified_at"] = datetime.now(timezone.utc).isoformat()
        elif "success_count" not in entry:
            entry["success_count"] = 0

        if "failure_count" not in entry:
            entry["failure_count"] = 0

        succ = int(entry.get("success_count") or 0)
        fail = int(entry.get("failure_count") or 0)
        entry["confidence"] = round((succ + 1) / (succ + fail + 2), 2)
        entry["version"] = int(entry.get("version") or 0) + 1
        if (verified_email or succeeded) and "last_verified_at" not in entry:
            entry["last_verified_at"] = datetime.now(timezone.utc).isoformat()

        entry["updated_at"] = datetime.now(timezone.utc).isoformat()
        store[dom] = entry
        _save_playbooks(store, playbook_path=playbook_path)
        return dict(entry)


def migrate_legacy_playbooks(playbook_path: str = DEFAULT_PLAYBOOK_PATH) -> Dict[str, Any]:
    """
    Safely and idempotently migrate legacy plaintext `credentials` in `agent_site_playbooks.json`
    into AES-256-GCM encrypted `agent_credential_vault.json` entries referenced by `vault_secret_ref`.
    Creates and verifies a backup before removing any plaintext credentials.
    Returns counts only — never secrets.
    """
    validate_master_key()
    pb_path = Path(playbook_path)
    if not pb_path.exists():
        return {
            "status": "NO_DATA",
            "domains_scanned": 0,
            "credentials_migrated": 0,
            "already_migrated": 0,
            "failed": 0,
            "backup_path": None,
        }

    with _PLAYBOOK_LOCK:
        store = load_playbooks(playbook_path)
        has_legacy = any(
            isinstance(e, dict) and isinstance(e.get("credentials"), dict) and bool(e.get("credentials"))
            for e in store.values()
        )
        if not has_legacy:
            already = sum(
                len(e.get("credential_refs") or {})
                for e in store.values()
                if isinstance(e, dict)
            )
            return {
                "status": "ALREADY_MIGRATED",
                "domains_scanned": len(store),
                "credentials_migrated": 0,
                "already_migrated": already,
                "failed": 0,
                "backup_path": None,
            }

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = pb_path.with_name(f"{pb_path.name}.bak.{ts}")
        shutil.copy2(pb_path, backup_path)
        try:
            os.chmod(backup_path, 0o600)
        except Exception:
            pass
        # Verify backup integrity before modifying anything
        backup_data = json.loads(backup_path.read_text(encoding="utf-8"))
        if not isinstance(backup_data, dict) or set(backup_data.keys()) != set(store.keys()):
            raise RuntimeError("Backup verification failed before playbook migration.")

        v_path = _vault_path_for(playbook_path)
        vault_data = _load_json_dict(v_path)
        migrated_count = 0
        already_count = 0
        failed_count = 0

        for dom, raw_entry in list(store.items()):
            if not isinstance(raw_entry, dict):
                continue
            entry = dict(raw_entry)
            refs = dict(entry.get("credential_refs") or {})
            already_count += len(refs)
            legacy_creds = entry.get("credentials")
            if isinstance(legacy_creds, dict) and legacy_creds:
                remaining_legacy: Dict[str, str] = {}
                for em_raw, pwd_raw in legacy_creds.items():
                    em = str(em_raw or "").strip().lower()
                    pwd = str(pwd_raw or "")
                    if not em or not pwd or pwd == "********":
                        continue
                    try:
                        plain = decrypt_vault_value(pwd) if pwd.startswith(ENCRYPTED_PREFIX) else pwd
                        enc = encrypt_vault_value(plain)
                        if decrypt_vault_value(enc) != plain:
                            raise ValueError("Round-trip verification mismatch")
                        ref = _make_vault_ref(dom, em)
                        vault_data[ref] = enc
                        refs[em] = ref
                        entry["vault_secret_ref"] = ref
                        migrated_count += 1
                    except Exception:
                        failed_count += 1
                        remaining_legacy[em_raw] = pwd_raw
                entry["credential_refs"] = refs
                if remaining_legacy:
                    entry["credentials"] = remaining_legacy
                else:
                    entry.pop("credentials", None)
                entry["updated_at"] = datetime.now(timezone.utc).isoformat()
                store[dom] = entry

        _save_json_dict(vault_data, v_path)
        _save_playbooks(store, playbook_path=playbook_path)

        return {
            "status": "MIGRATED" if failed_count == 0 else "PARTIAL",
            "domains_scanned": len(store),
            "credentials_migrated": migrated_count,
            "already_migrated": already_count,
            "failed": failed_count,
            "backup_path": str(backup_path),
        }


def record_playbook_failure(
    domain_or_url: str,
    reason: str = "",
    playbook_path: str = DEFAULT_PLAYBOOK_PATH,
) -> Dict[str, Any]:
    """Increment failure_count and recompute confidence for a domain playbook without storing secrets."""
    dom = _normalize_domain(domain_or_url)
    if not dom:
        return {}
    with _PLAYBOOK_LOCK:
        store = load_playbooks(playbook_path)
        entry = dict(store.get(dom) or {})
        if not entry:
            return {}
        entry["failure_count"] = int(entry.get("failure_count") or 0) + 1
        succ = int(entry.get("success_count") or 0)
        fail = int(entry.get("failure_count") or 0)
        entry["confidence"] = round((succ + 1) / (succ + fail + 2), 2)
        if reason:
            entry["last_failure_reason"] = str(reason)[:160]
        entry["updated_at"] = datetime.now(timezone.utc).isoformat()
        store[dom] = entry
        _save_playbooks(store, playbook_path=playbook_path)
        return dict(entry)


def is_playbook_stale(
    entry: Dict[str, Any],
    max_age_days: int = 30,
    min_confidence: float = 0.45,
) -> bool:
    """Return True if a playbook is stale by age or degraded confidence."""
    if not entry:
        return False
    conf = entry.get("confidence")
    if conf is not None and float(conf) < min_confidence:
        return True
    ts_raw = str(entry.get("last_verified_at") or entry.get("updated_at") or "").strip()
    if not ts_raw:
        return False
    try:
        ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts) > timedelta(days=max_age_days)
    except Exception:
        return False


def rollback_site_playbook(
    domain_or_url: str,
    target_version: Optional[int] = None,
    playbook_path: str = DEFAULT_PLAYBOOK_PATH,
) -> Optional[Dict[str, Any]]:
    """Restore a prior playbook snapshot from `history` when selectors/routes regress."""
    dom = _normalize_domain(domain_or_url)
    if not dom:
        return None
    with _PLAYBOOK_LOCK:
        store = load_playbooks(playbook_path)
        entry = dict(store.get(dom) or {})
        history = list(entry.get("history") or [])
        if not history:
            return None
        chosen = None
        if target_version is not None:
            for snap in reversed(history):
                if int(snap.get("version") or 0) == int(target_version):
                    chosen = snap
                    break
        if chosen is None:
            chosen = history.pop()
        else:
            history.remove(chosen)
        entry["auth_url"] = chosen.get("auth_url")
        entry["profile_or_submit_url"] = chosen.get("profile_or_submit_url")
        entry["platform_family"] = chosen.get("platform_family", entry.get("platform_family", "generic"))
        entry["history"] = history
        entry["version"] = int(entry.get("version") or 1) + 1
        entry["updated_at"] = datetime.now(timezone.utc).isoformat()
        store[dom] = entry
        _save_playbooks(store, playbook_path=playbook_path)
        return dict(entry)


def _metrics_path_for(playbook_path: str) -> Path:
    return Path(playbook_path).parent / "agent_auth_metrics.json"


def record_auth_attempt(
    domain_or_url: str,
    flow: str,
    outcome: str,
    *,
    human_handoff: bool = False,
    recovered: bool = False,
    false_success: bool = False,
    playbook_path: str = DEFAULT_PLAYBOOK_PATH,
) -> Dict[str, Any]:
    """Record a redacted auth attempt for benchmark metrics (never stores secrets)."""
    dom = _normalize_domain(domain_or_url) or "unknown"
    m_path = _metrics_path_for(playbook_path)
    with _PLAYBOOK_LOCK:
        data = _load_json_dict(m_path)
        attempts = list(data.get("attempts") or [])
        attempts.append({
            "domain": dom,
            "flow": str(flow or "UNKNOWN")[:32],
            "outcome": str(outcome or "UNKNOWN")[:32],
            "human_handoff": bool(human_handoff),
            "recovered": bool(recovered),
            "false_success": bool(false_success),
            "ts": datetime.now(timezone.utc).isoformat(),
        })
        data["attempts"] = attempts[-500:]
        _save_json_dict(data, m_path)
    return compute_auth_metrics(playbook_path=playbook_path)


def compute_auth_metrics(playbook_path: str = DEFAULT_PLAYBOOK_PATH) -> Dict[str, Any]:
    """Compute the 6 authentication reliability metrics across recorded attempts."""
    data = _load_json_dict(_metrics_path_for(playbook_path))
    attempts = list(data.get("attempts") or [])
    total = len(attempts)
    login_atts = [a for a in attempts if a.get("flow") == "LOGIN"]
    signup_atts = [a for a in attempts if a.get("flow") == "SIGNUP"]
    reported_succ = [a for a in attempts if a.get("outcome") in ("AUTHENTICATED", "SUBMITTED", "LIVE_VERIFIED")]
    recoverable = [a for a in attempts if a.get("outcome") in ("RECOVERED", "FAILED") or a.get("recovered")]
    handoffs = [a for a in attempts if a.get("human_handoff")]

    return {
        "total_attempts": total,
        "verified_login_success_rate": round(sum(1 for a in login_atts if a.get("outcome") in ("AUTHENTICATED", "SUBMITTED", "LIVE_VERIFIED")) / len(login_atts), 3) if login_atts else 0.0,
        "verified_signup_success_rate": round(sum(1 for a in signup_atts if a.get("outcome") in ("AUTHENTICATED", "SUBMITTED", "LIVE_VERIFIED")) / len(signup_atts), 3) if signup_atts else 0.0,
        "false_success_rate": round(sum(1 for a in reported_succ if a.get("false_success")) / len(reported_succ), 3) if reported_succ else 0.0,
        "recovery_rate": round(sum(1 for a in recoverable if a.get("recovered")) / len(recoverable), 3) if recoverable else 0.0,
        "human_handoff_rate": round(len(handoffs) / total, 3) if total else 0.0,
    }


def cleanup_stale_diagnostic_artifacts(directory: str, max_age_hours: int = 24) -> int:
    """Delete expired temporary diagnostic screenshots/traces older than `max_age_hours`."""
    root = Path(directory)
    if not root.exists() or not root.is_dir():
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    removed = 0
    for item in root.iterdir():
        if not item.is_file():
            continue
        if item.suffix.lower() not in (".png", ".jpg", ".jpeg", ".zip", ".har", ".trace"):
            continue
        try:
            mtime = datetime.fromtimestamp(item.stat().st_mtime, tz=timezone.utc)
            if mtime < cutoff:
                item.unlink(missing_ok=True)
                removed += 1
        except Exception:
            continue
    return removed
