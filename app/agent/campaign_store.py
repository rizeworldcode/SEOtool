"""
LinkPilot AI — Dual RAM + MongoDB Campaign & Task Queue Store for Backlink Agent.
app/agent/campaign_store.py

Manages backlink submission campaigns and per-URL execution tasks so the Web UI
dashboard (`rizemetricstool.com`) and the Local Desktop Chrome Agent stay synced
in real time over REST API and/or MongoDB.
"""

from __future__ import annotations

import secrets
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from loguru import logger

from app.authority.ondemand import normalize_user_target
from app.authority.submission_classifier import detect_submission_opportunity
from app.database.mongo_store import _get_mongo_db, canonicalize_unique_url_key
from app.security.crypto import (
    ENCRYPTED_PREFIX,
    decrypt_vault_value,
    encrypt_vault_value,
    validate_master_key,
)

_STORE_LOCK = threading.Lock()
_RAM_CAMPAIGNS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_RAM_TASKS: Dict[str, List[Dict[str, Any]]] = {}
MAX_RAM_CAMPAIGNS = 100

VALID_TASK_STATUSES = {
    "PENDING",
    "RUNNING",
    "NEEDS_USER_ACTION",
    "SUBMITTED",
    "LIVE_VERIFIED",
    "SKIPPED",
    "FAILED",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _compute_task_summary(tasks: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {
        "total": len(tasks),
        "pending": 0,
        "running": 0,
        "needs_user_action": 0,
        "submitted": 0,
        "live_verified": 0,
        "skipped": 0,
        "failed": 0,
        "completed_total": 0,
    }
    for t in tasks:
        st = (t.get("status") or "PENDING").upper()
        key = st.lower()
        if key in counts:
            counts[key] += 1
        if st in ("SUBMITTED", "LIVE_VERIFIED"):
            counts["completed_total"] += 1
    return counts


def create_agent_campaign(
    project_kit: Dict[str, Any],
    target_items: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Create a new Backlink Agent Campaign and populate its ordered task queue
    from the user's filtered High-Quality URLs.
    """
    campaign_id = f"camp_{secrets.token_hex(5)}"
    now_iso = _utc_now()

    clean_tasks: List[Dict[str, Any]] = []
    seen_urls: set[str] = set()

    for idx, raw_item in enumerate(target_items):
        raw_u = str(raw_item.get("target_url") or raw_item.get("input_url") or raw_item.get("url") or "").strip()
        if not raw_u:
            continue
        try:
            t_url, _tk, _ru, s_bound = normalize_user_target(raw_u)
            canon_u = canonicalize_unique_url_key(t_url, s_bound) or t_url
        except Exception:
            continue
        if not canon_u or canon_u in seen_urls:
            continue
        seen_urls.add(canon_u)

        sub_prof = raw_item.get("submission_profile")
        if not isinstance(sub_prof, dict) or not sub_prof.get("primary_type"):
            sub_prof = detect_submission_opportunity(canon_u, fetch_live=False)

        task_doc: Dict[str, Any] = {
            "task_id": f"task_{idx + 1:04d}_{secrets.token_hex(3)}",
            "campaign_id": campaign_id,
            "order_index": len(clean_tasks) + 1,
            "target_url": canon_u,
            "domain_name": raw_item.get("domain_name") or s_bound,
            "lp_da_display": round(float(raw_item.get("lp_da_display") or 0.0), 1),
            "target_pa_display": round(float(raw_item.get("target_pa_display") or 0.0), 1),
            "moz_spam_score_pct": round(float(raw_item.get("moz_spam_score_pct") or 1.0), 1),
            "submission_type": sub_prof.get("primary_type") or "Profile Creation",
            "secondary_types": list(sub_prof.get("secondary_types") or []),
            "action_url": sub_prof.get("action_url") or canon_u,
            "link_type_hint": sub_prof.get("link_type_hint") or "Unknown",
            "status": "PENDING",
            "submitted_backlink_url": "",
            "notes": "",
            "step_log": [f"[{now_iso[:19]}] Queued for {sub_prof.get('primary_type') or 'submission'}"],
            "updated_at": now_iso,
        }
        clean_tasks.append(task_doc)

    stored_kit = dict(project_kit)
    raw_pwd = str(stored_kit.get("signup_password") or "").strip()
    if raw_pwd and raw_pwd != "********":
        stored_kit["signup_password_enc"] = encrypt_vault_value(raw_pwd)
        stored_kit["signup_password"] = "********"

    campaign_doc: Dict[str, Any] = {
        "campaign_id": campaign_id,
        "project_url": stored_kit.get("project_url") or "",
        "brand_name": stored_kit.get("brand_name") or "",
        "project_kit": stored_kit,
        "status": "READY" if clean_tasks else "EMPTY",
        "created_at": now_iso,
        "updated_at": now_iso,
    }

    with _STORE_LOCK:
        _RAM_CAMPAIGNS[campaign_id] = campaign_doc
        _RAM_CAMPAIGNS.move_to_end(campaign_id)
        _RAM_TASKS[campaign_id] = clean_tasks
        while len(_RAM_CAMPAIGNS) > MAX_RAM_CAMPAIGNS:
            old_id, _ = _RAM_CAMPAIGNS.popitem(last=False)
            _RAM_TASKS.pop(old_id, None)

    db = _get_mongo_db()
    if db is not None:
        try:
            db["agent_campaigns"].update_one(
                {"campaign_id": campaign_id},
                {"$set": campaign_doc},
                upsert=True,
            )
            if clean_tasks:
                db["agent_tasks"].insert_many([dict(t) for t in clean_tasks], ordered=False)
        except Exception as exc:
            logger.warning(f"MongoDB campaign creation persistence note: {exc}")

    return get_agent_campaign(campaign_id, include_secrets=False) or campaign_doc


def _load_campaign_from_mongo_if_needed(campaign_id: str) -> None:
    with _STORE_LOCK:
        if campaign_id in _RAM_CAMPAIGNS:
            return
    db = _get_mongo_db()
    if db is None:
        return
    try:
        c_doc = db["agent_campaigns"].find_one({"campaign_id": campaign_id}, {"_id": 0})
        if not c_doc:
            return
        t_docs = list(
            db["agent_tasks"].find({"campaign_id": campaign_id}, {"_id": 0}).sort("order_index", 1)
        )
        with _STORE_LOCK:
            _RAM_CAMPAIGNS[campaign_id] = c_doc
            _RAM_TASKS[campaign_id] = t_docs
    except Exception as exc:
        logger.debug(f"MongoDB campaign load skipped: {exc}")


def _resolve_latest_campaign_id() -> Optional[str]:
    db = _get_mongo_db()
    if db is not None:
        try:
            doc = db["agent_campaigns"].find_one({}, {"campaign_id": 1}, sort=[("created_at", -1)])
            if doc and doc.get("campaign_id"):
                return str(doc["campaign_id"])
        except Exception:
            pass
    with _STORE_LOCK:
        if _RAM_CAMPAIGNS:
            return next(reversed(_RAM_CAMPAIGNS))
    return None


def get_agent_campaign(campaign_id: str, include_secrets: bool = False) -> Optional[Dict[str, Any]]:
    """Return full campaign state, live summary counts, and task list."""
    if not campaign_id:
        return None
    if campaign_id.lower() == "latest":
        resolved = _resolve_latest_campaign_id()
        if not resolved:
            return None
        campaign_id = resolved
    _load_campaign_from_mongo_if_needed(campaign_id)

    # Refresh from MongoDB if configured so multi-worker / external updates stay synced
    db = _get_mongo_db()
    if db is not None:
        try:
            c_doc = db["agent_campaigns"].find_one({"campaign_id": campaign_id}, {"_id": 0})
            if c_doc:
                t_docs = list(
                    db["agent_tasks"].find({"campaign_id": campaign_id}, {"_id": 0}).sort("order_index", 1)
                )
                with _STORE_LOCK:
                    _RAM_CAMPAIGNS[campaign_id] = c_doc
                    _RAM_TASKS[campaign_id] = t_docs
        except Exception:
            pass

    with _STORE_LOCK:
        c_doc = _RAM_CAMPAIGNS.get(campaign_id)
        if not c_doc:
            return None
        tasks_copy = [dict(t) for t in (_RAM_TASKS.get(campaign_id) or [])]
        kit_copy = dict(c_doc.get("project_kit") or {})
        enc_pwd = str(kit_copy.pop("signup_password_enc", "") or "")
        if include_secrets:
            if enc_pwd:
                kit_copy["signup_password"] = decrypt_vault_value(enc_pwd)
            elif str(kit_copy.get("signup_password") or "").startswith(ENCRYPTED_PREFIX):
                kit_copy["signup_password"] = decrypt_vault_value(str(kit_copy["signup_password"]))
        elif kit_copy.get("signup_password") or enc_pwd:
            kit_copy["signup_password"] = "********"
        summary = _compute_task_summary(tasks_copy)
        camp_status = c_doc.get("status") or "READY"
        if summary["total"] > 0 and summary["pending"] == 0 and summary["running"] == 0:
            camp_status = "COMPLETED" if summary["needs_user_action"] == 0 else "AWAITING_USER"
        elif summary["running"] > 0:
            camp_status = "RUNNING"

        return {
            "campaign_id": campaign_id,
            "project_url": c_doc.get("project_url") or "",
            "brand_name": c_doc.get("brand_name") or "",
            "status": camp_status,
            "created_at": c_doc.get("created_at") or "",
            "updated_at": c_doc.get("updated_at") or "",
            "project_kit": kit_copy,
            "summary": summary,
            "tasks": tasks_copy,
        }


def claim_next_agent_task(
    campaign_id: str,
    worker_id: str = "local-desktop-agent",
) -> Dict[str, Any]:
    """
    Atomically claim the next `PENDING` task in the campaign queue for execution
    by the Local Desktop Browser Agent, returning both `task` and full `project_kit`.
    """
    _load_campaign_from_mongo_if_needed(campaign_id)
    now_iso = _utc_now()
    claimed_task: Optional[Dict[str, Any]] = None
    project_kit: Dict[str, Any] = {}

    with _STORE_LOCK:
        c_doc = _RAM_CAMPAIGNS.get(campaign_id)
        if not c_doc:
            return {"status": "NOT_FOUND", "error_message": f"Campaign not found: {campaign_id}"}
        project_kit = dict(c_doc.get("project_kit") or {})
        enc_pwd = str(project_kit.pop("signup_password_enc", "") or "")
        if enc_pwd:
            project_kit["signup_password"] = decrypt_vault_value(enc_pwd)
        elif str(project_kit.get("signup_password") or "").startswith(ENCRYPTED_PREFIX):
            project_kit["signup_password"] = decrypt_vault_value(str(project_kit["signup_password"]))
        tasks = _RAM_TASKS.get(campaign_id) or []
        for t in tasks:
            if t.get("status") == "PENDING":
                t["status"] = "RUNNING"
                t["worker_id"] = worker_id
                t["updated_at"] = now_iso
                logs = list(t.get("step_log") or [])
                logs.append(f"[{now_iso[:19]}] Claimed by {worker_id} — opening browser")
                t["step_log"] = logs[-12:]
                claimed_task = dict(t)
                c_doc["status"] = "RUNNING"
                c_doc["updated_at"] = now_iso
                break

    if claimed_task is None:
        camp = get_agent_campaign(campaign_id, include_secrets=False)
        return {
            "status": "QUEUE_EMPTY",
            "campaign_id": campaign_id,
            "summary": (camp or {}).get("summary") or {},
            "task": None,
        }

    db = _get_mongo_db()
    if db is not None:
        try:
            db["agent_tasks"].update_one(
                {"campaign_id": campaign_id, "task_id": claimed_task["task_id"]},
                {
                    "$set": {
                        "status": "RUNNING",
                        "worker_id": worker_id,
                        "updated_at": now_iso,
                        "step_log": claimed_task["step_log"],
                    }
                },
            )
            db["agent_campaigns"].update_one(
                {"campaign_id": campaign_id},
                {"$set": {"status": "RUNNING", "updated_at": now_iso}},
            )
        except Exception as exc:
            logger.debug(f"MongoDB claim update skipped: {exc}")

    return {
        "status": "OK",
        "campaign_id": campaign_id,
        "project_kit": project_kit,
        "task": claimed_task,
    }


def update_agent_task(
    campaign_id: str,
    task_id: str,
    status: str,
    submitted_backlink_url: str = "",
    notes: str = "",
    log_line: str = "",
    worker_id: Optional[str] = None,
    allow_admin_override: bool = False,
) -> Optional[Dict[str, Any]]:
    """Update a campaign task's execution status, proof URL, and step log."""
    norm_status = (status or "PENDING").strip().upper()
    if norm_status not in VALID_TASK_STATUSES:
        norm_status = "FAILED"

    _load_campaign_from_mongo_if_needed(campaign_id)
    now_iso = _utc_now()
    updated_task: Optional[Dict[str, Any]] = None

    with _STORE_LOCK:
        c_doc = _RAM_CAMPAIGNS.get(campaign_id)
        tasks = _RAM_TASKS.get(campaign_id) or []
        if not c_doc:
            return None
        for t in tasks:
            if t.get("task_id") == task_id:
                assigned_worker = str(t.get("worker_id") or "").strip()
                if (
                    not allow_admin_override
                    and worker_id is not None
                    and t.get("status") == "RUNNING"
                    and assigned_worker
                    and assigned_worker != worker_id
                ):
                    raise PermissionError(
                        f"Task {task_id} is currently claimed by another worker."
                    )
                t["status"] = norm_status
                t["updated_at"] = now_iso
                if submitted_backlink_url:
                    t["submitted_backlink_url"] = submitted_backlink_url
                if notes:
                    t["notes"] = notes[:400]
                if log_line:
                    logs = list(t.get("step_log") or [])
                    logs.append(f"[{now_iso[:19]}] {log_line[:240]}")
                    t["step_log"] = logs[-15:]
                updated_task = dict(t)
                c_doc["updated_at"] = now_iso
                break

    if updated_task is None:
        return None

    db = _get_mongo_db()
    if db is not None:
        try:
            db["agent_tasks"].update_one(
                {"campaign_id": campaign_id, "task_id": task_id},
                {
                    "$set": {
                        "status": updated_task["status"],
                        "submitted_backlink_url": updated_task.get("submitted_backlink_url") or "",
                        "notes": updated_task.get("notes") or "",
                        "step_log": updated_task.get("step_log") or [],
                        "updated_at": now_iso,
                    }
                },
            )
            db["agent_campaigns"].update_one(
                {"campaign_id": campaign_id},
                {"$set": {"updated_at": now_iso}},
            )
        except Exception as exc:
            logger.debug(f"MongoDB task update skipped: {exc}")

    return updated_task


def reset_unfinished_agent_tasks(campaign_id: str, include_submitted: bool = False) -> int:
    """Reset unfinished (or all non-LIVE_VERIFIED if `include_submitted=True`) tasks back to PENDING."""
    if campaign_id.lower() == "latest":
        resolved = _resolve_latest_campaign_id()
        if not resolved:
            return 0
        campaign_id = resolved
    _load_campaign_from_mongo_if_needed(campaign_id)
    now_iso = _utc_now()
    reset_count = 0
    target_statuses = (
        ("RUNNING", "FAILED", "NEEDS_USER_ACTION", "SUBMITTED", "SKIPPED")
        if include_submitted
        else ("RUNNING", "FAILED", "NEEDS_USER_ACTION")
    )

    with _STORE_LOCK:
        tasks = _RAM_TASKS.get(campaign_id) or []
        for t in tasks:
            if t.get("status") in target_statuses:
                t["status"] = "PENDING"
                t["updated_at"] = now_iso
                reset_count += 1

    db = _get_mongo_db()
    if db is not None:
        try:
            res = db["agent_tasks"].update_many(
                {"campaign_id": campaign_id, "status": {"$in": list(target_statuses)}},
                {"$set": {"status": "PENDING", "updated_at": now_iso}},
            )
            reset_count = max(reset_count, int(res.modified_count))
        except Exception as exc:
            logger.debug(f"MongoDB reset_unfinished skipped: {exc}")
    return reset_count


def migrate_legacy_campaigns() -> Dict[str, Any]:
    """
    Safely and idempotently encrypt plaintext `signup_password` fields in both RAM
    and MongoDB `agent_campaigns`, creating a MongoDB backup before modifying records.
    Returns counts only — never secrets.
    """
    validate_master_key()
    scanned = 0
    migrated = 0
    already = 0
    failed = 0
    now_iso = _utc_now()

    with _STORE_LOCK:
        for cid, c_doc in list(_RAM_CAMPAIGNS.items()):
            scanned += 1
            kit = dict(c_doc.get("project_kit") or {})
            raw_pwd = str(kit.get("signup_password") or "").strip()
            enc_pwd = str(kit.get("signup_password_enc") or "").strip()
            if enc_pwd and (not raw_pwd or raw_pwd == "********"):
                already += 1
                continue
            if raw_pwd and raw_pwd != "********":
                try:
                    plain = decrypt_vault_value(raw_pwd) if raw_pwd.startswith(ENCRYPTED_PREFIX) else raw_pwd
                    enc = encrypt_vault_value(plain)
                    if decrypt_vault_value(enc) != plain:
                        raise ValueError("Round-trip verification failed")
                    kit["signup_password_enc"] = enc
                    kit["signup_password"] = "********"
                    c_doc["project_kit"] = kit
                    c_doc["updated_at"] = now_iso
                    migrated += 1
                except Exception:
                    failed += 1
            else:
                already += 1

    db = _get_mongo_db()
    if db is not None:
        try:
            docs = list(db["agent_campaigns"].find({}))
            for doc in docs:
                cid = str(doc.get("campaign_id") or "")
                kit = dict(doc.get("project_kit") or {})
                raw_pwd = str(kit.get("signup_password") or "").strip()
                enc_pwd = str(kit.get("signup_password_enc") or "").strip()
                if enc_pwd and (not raw_pwd or raw_pwd == "********"):
                    continue
                if raw_pwd and raw_pwd != "********":
                    scanned += 1
                    try:
                        # Backup original document before modifying
                        backup_doc = {k: v for k, v in doc.items() if k != "_id"}
                        backup_doc["backed_up_at"] = now_iso
                        db["agent_campaigns_backup"].update_one(
                            {"campaign_id": cid},
                            {"$setOnInsert": backup_doc},
                            upsert=True,
                        )
                        plain = decrypt_vault_value(raw_pwd) if raw_pwd.startswith(ENCRYPTED_PREFIX) else raw_pwd
                        enc = encrypt_vault_value(plain)
                        if decrypt_vault_value(enc) != plain:
                            raise ValueError("Round-trip verification failed")
                        kit["signup_password_enc"] = enc
                        kit["signup_password"] = "********"
                        db["agent_campaigns"].update_one(
                            {"campaign_id": cid},
                            {"$set": {"project_kit": kit, "updated_at": now_iso}},
                        )
                        migrated += 1
                    except Exception:
                        failed += 1
        except Exception as exc:
            logger.warning(f"MongoDB campaign migration note: {exc}")

    return {
        "status": "MIGRATED" if failed == 0 else "PARTIAL",
        "campaigns_scanned": scanned,
        "campaigns_migrated": migrated,
        "already_migrated": already,
        "failed": failed,
    }
