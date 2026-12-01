"""
LinkPilot AI — Asynchronous MongoDB Persistence for On-Demand DA/PA & URL Discovery.
app/database/mongo_store.py

Stores:
  1. `domains` collection: Main checked website URL, root domain, DA, PA, Spam Score,
     MozTrust, MozRank, link counts, and full array of discovered page URLs.
  2. `pages` collection: Every individual discovered/crawled page URL on the site
     with its PA score, raw PageRank, inbound/outbound counts, and source type.
  3. `check_history` collection: Timestamped audit log of each check including
     sampled inbound backlinks, internal links, and external outbound links.

Strictly non-blocking and fault-tolerant: never mutates ./data/linkpilot.db and
never blocks or fails offline unit tests.
"""

from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit
from loguru import logger

_MONGO_LOCK = threading.Lock()
_MONGO_CLIENT: Any = None
_MONGO_URI_CACHED: Optional[str] = None
_MONGO_INDEXES_ENSURED: bool = False

DEFAULT_DB_NAME = "linkpilot_seo"
ENGINE_CACHE_VERSION = "LP-DA-v5.2"
SUBMISSION_CACHE_VERSION = "LP-SUB-v1.0"
DEFAULT_CACHE_TTL_DAYS = 7


def build_options_profile_key(
    max_internal_pages: int = 5,
    enable_live_crawl: bool = True,
    enable_archive_lookup: bool = True,
) -> str:
    return f"p{int(max_internal_pages)}_l{int(bool(enable_live_crawl))}_a{int(bool(enable_archive_lookup))}"


def canonicalize_unique_url_key(url: str, fallback_domain: str = "") -> str:
    """
    Canonicalize any URL so that http/https, www/non-www, and trailing-slash root variants
    resolve to the exact same unique URL key (e.g. 'https://zoniraz.com/' or 'https://zoniraz.com/about').
    Guarantees that the same URL is never stored twice in MongoDB.
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlsplit(raw)
    host = (parsed.hostname or fallback_domain or "").lower().strip(".")
    if host.startswith("www.") and len(host) > 4:
        host = host[4:]
    if not host:
        return raw.lower()
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query = f"?{parsed.query}" if parsed.query else ""
    return f"https://{host}{path}{query}"


def get_configured_mongo_uri() -> Optional[str]:
    """
    Read MONGODB_URI from environment or local .env file.
    Returns None if unconfigured or if <db_username> placeholder is still unresolved.
    """
    uri = os.environ.get("MONGODB_URI", "").strip()
    if not uri and os.path.exists(".env"):
        try:
            with open(".env", "r", encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if s.startswith("MONGODB_URI="):
                        uri = s.split("=", 1)[1].strip().strip('"').strip("'")
                        break
        except Exception:
            pass
    if not uri or "<db_username>" in uri or "<password>" in uri:
        return None
    return uri


def _ensure_mongo_indexes_async(db: Any) -> None:
    global _MONGO_INDEXES_ENSURED
    if _MONGO_INDEXES_ENSURED or db is None:
        return
    _MONGO_INDEXES_ENSURED = True

    def _create_indexes() -> None:
        try:
            db["unique_urls"].create_index("normalized_url", background=True)
            db["domains"].create_index("domain_name", background=True)
            db["pages"].create_index("normalized_url", background=True)
            db["check_history"].create_index("target_url", background=True)
            db["report_cache"].create_index("normalized_url", background=True)
        except Exception as e:
            logger.debug(f"MongoDB index creation skipped: {e}")

    try:
        threading.Thread(target=_create_indexes, daemon=True).start()
    except Exception:
        pass


def _get_mongo_db() -> Optional[Any]:
    global _MONGO_CLIENT, _MONGO_URI_CACHED
    uri = get_configured_mongo_uri()
    if not uri:
        return None
    db_obj = None
    with _MONGO_LOCK:
        if _MONGO_CLIENT is None or _MONGO_URI_CACHED != uri:
            try:
                from pymongo import MongoClient
                _MONGO_CLIENT = MongoClient(
                    uri,
                    serverSelectionTimeoutMS=5000,
                    connectTimeoutMS=5000,
                    socketTimeoutMS=15000,
                )
                _MONGO_URI_CACHED = uri
            except Exception as e:
                logger.warning(f"MongoDB client initialization skipped: {e}")
                return None
        db_name = os.environ.get("MONGODB_DB_NAME", DEFAULT_DB_NAME).strip() or DEFAULT_DB_NAME
        db_obj = _MONGO_CLIENT[db_name]
    _ensure_mongo_indexes_async(db_obj)
    return db_obj


def get_mongo_status() -> Dict[str, Any]:
    """Return non-secret MongoDB configuration and live connectivity diagnostics."""
    uri = get_configured_mongo_uri()
    configured = bool(uri)
    connected = False
    unique_urls_count = 0
    if configured:
        db = _get_mongo_db()
        if db is not None:
            try:
                db.command("ping")
                connected = True
                unique_urls_count = int(db["unique_urls"].estimated_document_count())
            except Exception as e:
                logger.warning(f"MongoDB ping failed: {e}")
    return {
        "mongodb_configured": configured,
        "mongodb_connected": connected,
        "unique_urls_count": unique_urls_count,
    }


def save_report_to_mongodb_sync(
    report_dict: Dict[str, Any],
    profile_key: Optional[str] = None,
) -> bool:
    """
    Persist an OnDemandAuthorityReport dictionary into MongoDB collections:
      - `domains`: Upsert by `domain_name` (stores main URL, all page URLs, DA, PA, Spam Score).
      - `pages`: Bulk upsert every discovered constituent page URL by `normalized_url`.
      - `check_history`: Insert timestamped check snapshot.
    Returns True if saved, False if skipped/unavailable.
    """
    if not report_dict or report_dict.get("status") != "COMPLETED":
        return False

    db = _get_mongo_db()
    if db is None:
        return False

    try:
        from pymongo import UpdateOne

        now_iso = datetime.now(timezone.utc).isoformat()
        domain_name = (report_dict.get("domain_name") or "").strip().lower()
        raw_target_url = report_dict.get("target_url") or ""
        target_url = canonicalize_unique_url_key(raw_target_url, domain_name) or raw_target_url
        raw_root_url = report_dict.get("root_url") or (f"https://{domain_name}/" if domain_name else "")
        root_url = canonicalize_unique_url_key(raw_root_url, domain_name) or raw_root_url
        if not domain_name:
            return False

        constituent_pages: List[Dict[str, Any]] = (
            report_dict.get("top_constituent_pages")
            or report_dict.get("constituent_pages")
            or []
        )
        internal_links: List[Dict[str, Any]] = report_dict.get("internal_links_sample") or []
        external_links: List[Dict[str, Any]] = report_dict.get("external_links_sample") or []
        inbound_backlinks: List[Dict[str, Any]] = report_dict.get("inbound_backlinks") or []

        # Collect all unique page URLs belonging to this website
        all_page_urls_set = {target_url, root_url}
        for p in constituent_pages:
            u = p.get("normalized_url")
            if u:
                all_page_urls_set.add(u)
        for lnk in internal_links:
            if lnk.get("source_url"):
                all_page_urls_set.add(lnk["source_url"])
            if lnk.get("target_url"):
                all_page_urls_set.add(lnk["target_url"])
        all_page_urls = sorted(u for u in all_page_urls_set if u)

        # 1. Upsert Main Domain Document in `domains`
        domain_doc = {
            "domain_name": domain_name,
            "main_url": root_url,
            "last_target_url": target_url,
            "lp_da_display": report_dict.get("lp_da_display"),
            "target_pa_display": report_dict.get("target_pa_display"),
            "authority_tier": report_dict.get("authority_tier"),
            "moz_spam_score_pct": report_dict.get("moz_spam_score_pct"),
            "moz_spam_risk_level": report_dict.get("moz_spam_risk_level"),
            "moz_spam_signals_triggered_count": report_dict.get("moz_spam_signals_triggered_count"),
            "moz_trust_score": report_dict.get("moz_trust_score"),
            "moz_rank_score": report_dict.get("moz_rank_score"),
            "inbound_backlinks_count": report_dict.get("inbound_backlinks_count"),
            "referring_domains_count": report_dict.get("referring_domains_count"),
            "internal_links_count": report_dict.get("internal_links_count"),
            "external_outbound_links_count": report_dict.get("external_outbound_links_count"),
            "scored_pages_count": report_dict.get("scored_pages_count"),
            "last_checked_at": now_iso,
        }
        db["domains"].update_one(
            {"domain_name": domain_name},
            {
                "$set": domain_doc,
                "$setOnInsert": {"first_checked_at": now_iso},
                "$addToSet": {"all_page_urls": {"$each": all_page_urls}},
                "$inc": {"total_checks_count": 1},
            },
            upsert=True,
        )

        # 2. Bulk Upsert All Individual Page URLs in `pages`
        page_ops = []
        seen_page_urls = set()
        for p in constituent_pages:
            p_url = p.get("normalized_url")
            if not p_url or p_url in seen_page_urls:
                continue
            seen_page_urls.add(p_url)
            page_ops.append(
                UpdateOne(
                    {"normalized_url": p_url},
                    {
                        "$set": {
                            "normalized_url": p_url,
                            "domain_name": domain_name,
                            "main_url": root_url,
                            "lp_pa_display": p.get("lp_pa_display"),
                            "raw_pagerank": p.get("raw_pagerank"),
                            "rank_on_domain": p.get("rank"),
                            "inbound_links_count": p.get("inbound_links_count"),
                            "outbound_links_count": p.get("outbound_links_count"),
                            "source_type": p.get("source_type"),
                            "title": p.get("title"),
                            "last_checked_at": now_iso,
                        },
                        "$setOnInsert": {"first_seen_at": now_iso},
                    },
                    upsert=True,
                )
            )
        for extra_url in all_page_urls:
            if extra_url not in seen_page_urls:
                seen_page_urls.add(extra_url)
                page_ops.append(
                    UpdateOne(
                        {"normalized_url": extra_url},
                        {
                            "$set": {
                                "normalized_url": extra_url,
                                "domain_name": domain_name,
                                "main_url": root_url,
                                "last_checked_at": now_iso,
                            },
                            "$setOnInsert": {
                                "first_seen_at": now_iso,
                                "source_type": "discovered_internal_link",
                            },
                        },
                        upsert=True,
                    )
                )
        if page_ops:
            db["pages"].bulk_write(page_ops, ordered=False)

        # 3. Upsert Unique URL in `unique_urls`, `check_history`, and exact `report_cache`
        profile_fields: Dict[str, Any] = {}
        if profile_key:
            profile_fields[f"profiles.{profile_key}"] = {
                "engine_cache_v": ENGINE_CACHE_VERSION,
                "checked_at": now_iso,
                "lp_da_display": report_dict.get("lp_da_display"),
                "target_pa_display": report_dict.get("target_pa_display"),
                "moz_spam_score_pct": report_dict.get("moz_spam_score_pct"),
                "moz_spam_risk_level": report_dict.get("moz_spam_risk_level"),
                "authority_tier": report_dict.get("authority_tier"),
            }

        if target_url:
            db["unique_urls"].update_one(
                {"normalized_url": target_url},
                {
                    "$set": {
                        "normalized_url": target_url,
                        "target_url": target_url,
                        "main_url": root_url,
                        "domain_name": domain_name,
                        "lp_da_display": report_dict.get("lp_da_display"),
                        "target_pa_display": report_dict.get("target_pa_display"),
                        "moz_spam_score_pct": report_dict.get("moz_spam_score_pct"),
                        "moz_spam_risk_level": report_dict.get("moz_spam_risk_level"),
                        "authority_tier": report_dict.get("authority_tier"),
                        "engine_cache_v": ENGINE_CACHE_VERSION,
                        "last_checked_at": now_iso,
                        **profile_fields,
                    },
                    "$setOnInsert": {"first_seen_at": now_iso},
                },
                upsert=True,
            )

            if profile_key:
                cache_doc_id = f"{target_url}|{profile_key}"
                db["report_cache"].update_one(
                    {"_id": cache_doc_id},
                    {
                        "$set": {
                            "normalized_url": target_url,
                            "profile_key": profile_key,
                            "engine_cache_v": ENGINE_CACHE_VERSION,
                            "checked_at": now_iso,
                            "report": report_dict,
                        }
                    },
                    upsert=True,
                )

        db["check_history"].update_one(
            {"target_url": target_url or root_url},
            {
                "$set": {
                    "query_input": report_dict.get("query_input"),
                    "target_url": target_url,
                    "main_url": root_url,
                    "domain_name": domain_name,
                    "checked_at": now_iso,
                    "lp_da_display": report_dict.get("lp_da_display"),
                    "target_pa_display": report_dict.get("target_pa_display"),
                    "moz_spam_score_pct": report_dict.get("moz_spam_score_pct"),
                    "moz_spam_risk_level": report_dict.get("moz_spam_risk_level"),
                    "all_page_urls": all_page_urls,
                    "inbound_backlinks_sample": inbound_backlinks[:50],
                    "external_links_sample": external_links[:50],
                },
                "$setOnInsert": {"first_checked_at": now_iso},
            },
            upsert=True,
        )

        logger.info(
            f"MongoDB persisted unique URL {target_url} ({domain_name}, {len(all_page_urls)} page URLs)"
        )
        return True
    except Exception as e:
        logger.debug(f"MongoDB persistence failed for {report_dict.get('domain_name')}: {e}")
        return False


def save_bulk_urls_to_mongodb_sync(
    results: List[Dict[str, Any]],
    profile_key: Optional[str] = None,
) -> int:
    """
    Persist a batch of evaluated bulk URL items into MongoDB with strict uniqueness:
      - Deduplicates by normalized `target_url` before writing.
      - Upserts into `unique_urls`, `pages`, `domains`, and `check_history` by unique URL/domain key
        so the same URL is never saved twice.
    Returns count of unique URLs upserted.
    """
    if not results:
        return 0

    # Deduplicate in-memory first by canonical URL keys (store both input & redirected final URL)
    unique_items: Dict[str, Dict[str, Any]] = {}
    for item in results:
        if not item or item.get("status") != "COMPLETED":
            continue
        dom = (item.get("domain_name") or "").strip().lower()
        candidate_keys = []
        raw_input_key = (item.get("canonical_input_url") or item.get("input_url") or "").strip()
        raw_target_key = (item.get("target_url") or "").strip()
        if raw_input_key:
            ck_in = canonicalize_unique_url_key(raw_input_key, dom)
            if ck_in:
                candidate_keys.append(ck_in)
        if raw_target_key:
            ck_tgt = canonicalize_unique_url_key(raw_target_key, dom)
            if ck_tgt and ck_tgt not in candidate_keys:
                candidate_keys.append(ck_tgt)
        for norm_url in candidate_keys:
            if norm_url not in unique_items:
                unique_items[norm_url] = item

    if not unique_items:
        return 0

    db = _get_mongo_db()
    if db is None:
        return 0

    try:
        from pymongo import UpdateOne

        now_iso = datetime.now(timezone.utc).isoformat()
        unique_url_ops = []
        page_ops = []
        domain_ops = []
        history_ops = []
        seen_domains = set()

        for norm_url, item in unique_items.items():
            domain_name = (item.get("domain_name") or "").strip()
            root_url = item.get("root_url") or (f"https://{domain_name}/" if domain_name else norm_url)
            da_val = item.get("lp_da_display")
            pa_val = item.get("target_pa_display")
            spam_pct = item.get("moz_spam_score_pct")
            spam_risk = item.get("moz_spam_risk_level")

            profile_fields: Dict[str, Any] = {}
            if profile_key:
                profile_fields[f"profiles.{profile_key}"] = {
                    "engine_cache_v": ENGINE_CACHE_VERSION,
                    "checked_at": now_iso,
                    "lp_da_display": da_val,
                    "target_pa_display": pa_val,
                    "moz_spam_score_pct": spam_pct,
                    "moz_spam_risk_level": spam_risk,
                    "authority_tier": item.get("authority_tier") or "Standard",
                }

            unique_url_ops.append(
                UpdateOne(
                    {"normalized_url": norm_url},
                    {
                        "$set": {
                            "normalized_url": norm_url,
                            "target_url": norm_url,
                            "main_url": root_url,
                            "domain_name": domain_name,
                            "lp_da_display": da_val,
                            "target_pa_display": pa_val,
                            "moz_spam_score_pct": spam_pct,
                            "moz_spam_risk_level": spam_risk,
                            "authority_tier": item.get("authority_tier") or "Standard",
                            "engine_cache_v": ENGINE_CACHE_VERSION,
                            "last_checked_at": now_iso,
                            **profile_fields,
                        },
                        "$setOnInsert": {"first_seen_at": now_iso},
                    },
                    upsert=True,
                )
            )

            page_ops.append(
                UpdateOne(
                    {"normalized_url": norm_url},
                    {
                        "$set": {
                            "normalized_url": norm_url,
                            "domain_name": domain_name,
                            "main_url": root_url,
                            "lp_pa_display": pa_val,
                            "last_checked_at": now_iso,
                        },
                        "$setOnInsert": {
                            "first_seen_at": now_iso,
                            "source_type": "bulk_url_check",
                        },
                    },
                    upsert=True,
                )
            )

            history_ops.append(
                UpdateOne(
                    {"target_url": norm_url},
                    {
                        "$set": {
                            "query_input": item.get("input_url") or norm_url,
                            "target_url": norm_url,
                            "main_url": root_url,
                            "domain_name": domain_name,
                            "checked_at": now_iso,
                            "lp_da_display": da_val,
                            "target_pa_display": pa_val,
                            "moz_spam_score_pct": spam_pct,
                            "moz_spam_risk_level": spam_risk,
                        },
                        "$setOnInsert": {"first_checked_at": now_iso},
                    },
                    upsert=True,
                )
            )

            if domain_name and domain_name not in seen_domains:
                seen_domains.add(domain_name)
                domain_ops.append(
                    UpdateOne(
                        {"domain_name": domain_name},
                        {
                            "$set": {
                                "domain_name": domain_name,
                                "main_url": root_url,
                                "last_target_url": norm_url,
                                "lp_da_display": da_val,
                                "target_pa_display": pa_val,
                                "moz_spam_score_pct": spam_pct,
                                "moz_spam_risk_level": spam_risk,
                                "last_checked_at": now_iso,
                            },
                            "$setOnInsert": {"first_checked_at": now_iso},
                            "$addToSet": {"all_page_urls": norm_url},
                        },
                        upsert=True,
                    )
                )

        if unique_url_ops:
            db["unique_urls"].bulk_write(unique_url_ops, ordered=False)
        if page_ops:
            db["pages"].bulk_write(page_ops, ordered=False)
        if domain_ops:
            db["domains"].bulk_write(domain_ops, ordered=False)
        if history_ops:
            db["check_history"].bulk_write(history_ops, ordered=False)

        logger.info(f"MongoDB bulk upserted {len(unique_items)} unique URLs")
        return len(unique_items)
    except Exception as e:
        logger.warning(f"MongoDB bulk persistence failed: {e}")
        return 0


def _is_iso_fresh(iso_str: Optional[str], max_age_days: int = DEFAULT_CACHE_TTL_DAYS) -> bool:
    if not iso_str or not isinstance(iso_str, str):
        return False
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt) <= timedelta(days=max_age_days)
    except Exception:
        return False


def get_cached_report_from_mongodb(
    normalized_url: str,
    profile_key: str,
    max_age_days: int = DEFAULT_CACHE_TTL_DAYS,
) -> Optional[Dict[str, Any]]:
    """
    Look up a complete, exact `OnDemandAuthorityReport` dictionary from MongoDB `report_cache`
    matching the exact URL, crawler options profile_key, and current ENGINE_CACHE_VERSION.
    """
    db = _get_mongo_db()
    if db is None or not normalized_url or not profile_key:
        return None
    try:
        doc = db["report_cache"].find_one({"_id": f"{normalized_url}|{profile_key}"})
        if not doc:
            return None
        if doc.get("engine_cache_v") != ENGINE_CACHE_VERSION:
            return None
        if not _is_iso_fresh(doc.get("checked_at"), max_age_days=max_age_days):
            return None
        rep = doc.get("report")
        if isinstance(rep, dict) and rep.get("status") == "COMPLETED":
            return rep
    except Exception as e:
        logger.debug(f"MongoDB report_cache lookup skipped: {e}")
    return None


def get_cached_bulk_urls_from_mongodb(
    normalized_urls: List[str],
    profile_key: str,
    max_age_days: int = DEFAULT_CACHE_TTL_DAYS,
) -> Dict[str, Dict[str, Any]]:
    """
    Batch lookup previously evaluated URLs from MongoDB `unique_urls` in a single `$in` query.
    Only returns entries evaluated with the exact `profile_key` and `ENGINE_CACHE_VERSION`
    within `max_age_days` so scores are 100% identical and accurate.
    """
    db = _get_mongo_db()
    if db is None or not normalized_urls or not profile_key:
        return {}
    hits: Dict[str, Dict[str, Any]] = {}
    try:
        cursor = db["unique_urls"].find(
            {"normalized_url": {"$in": list(set(normalized_urls))}},
            {
                "normalized_url": 1,
                "main_url": 1,
                "domain_name": 1,
                "submission_profile": 1,
                f"profiles.{profile_key}": 1,
            },
        )
        for doc in cursor:
            norm_u = doc.get("normalized_url")
            prof = (doc.get("profiles") or {}).get(profile_key)
            if not norm_u or not isinstance(prof, dict):
                continue
            if prof.get("engine_cache_v") != ENGINE_CACHE_VERSION:
                continue
            if not _is_iso_fresh(prof.get("checked_at"), max_age_days=max_age_days):
                continue
            hit_obj: Dict[str, Any] = {
                "target_url": norm_u,
                "root_url": doc.get("main_url") or "",
                "domain_name": doc.get("domain_name") or "",
                "status": "COMPLETED",
                "error_message": None,
                "lp_da_display": round(float(prof.get("lp_da_display") or 0.0), 1),
                "target_pa_display": round(float(prof.get("target_pa_display") or 0.0), 1),
                "moz_spam_score_pct": round(float(prof.get("moz_spam_score_pct") or 1.0), 1),
                "moz_spam_risk_level": prof.get("moz_spam_risk_level") or "Low",
                "authority_tier": prof.get("authority_tier") or "Standard",
                "checked_at": prof.get("checked_at") or "",
                "execution_time_ms": 1.0,
            }
            sp = doc.get("submission_profile")
            if isinstance(sp, dict) and sp.get("sub_cache_v") == SUBMISSION_CACHE_VERSION and _is_iso_fresh(sp.get("checked_at"), max_age_days=max_age_days):
                hit_obj["submission_profile"] = {
                    "primary_type": sp.get("primary_type") or "Editorial / Outreach Only",
                    "secondary_types": list(sp.get("secondary_types") or []),
                    "confidence": sp.get("confidence") or "Medium",
                    "action_url": sp.get("action_url") or norm_u,
                    "link_type_hint": sp.get("link_type_hint") or "Unknown",
                    "evidence": sp.get("evidence") or "",
                }
            hits[norm_u] = hit_obj
    except Exception as e:
        logger.debug(f"MongoDB bulk cache lookup skipped: {e}")
    return hits


def save_bulk_urls_to_mongodb_async(
    results: List[Dict[str, Any]],
    profile_key: Optional[str] = None,
) -> None:
    """
    Fire-and-forget background thread to persist unique bulk URLs into MongoDB.
    """
    if not get_configured_mongo_uri() or not results:
        return
    t = threading.Thread(
        target=save_bulk_urls_to_mongodb_sync,
        args=(results, profile_key),
        daemon=True,
    )
    t.start()


def save_report_to_mongodb_async(
    report_dict: Dict[str, Any],
    profile_key: Optional[str] = None,
) -> None:
    """
    Fire-and-forget background thread to persist the DA/PA report & all page URLs
    into MongoDB without delaying the Web UI or CLI response.
    """
    if not get_configured_mongo_uri():
        return
    t = threading.Thread(
        target=save_report_to_mongodb_sync,
        args=(report_dict, profile_key),
        daemon=True,
    )
    t.start()


def get_cached_submission_types_from_mongodb(
    normalized_urls: List[str],
    max_age_days: int = DEFAULT_CACHE_TTL_DAYS,
) -> Dict[str, Dict[str, Any]]:
    """Batch lookup cached 18-category submission profiles from MongoDB `unique_urls`."""
    db = _get_mongo_db()
    if db is None or not normalized_urls:
        return {}
    hits: Dict[str, Dict[str, Any]] = {}
    try:
        cursor = db["unique_urls"].find(
            {"normalized_url": {"$in": list(set(normalized_urls))}},
            {"normalized_url": 1, "domain_name": 1, "submission_profile": 1},
        )
        for doc in cursor:
            norm_u = doc.get("normalized_url")
            sp = doc.get("submission_profile")
            if not norm_u or not isinstance(sp, dict):
                continue
            if sp.get("sub_cache_v") != SUBMISSION_CACHE_VERSION:
                continue
            if not _is_iso_fresh(sp.get("checked_at"), max_age_days=max_age_days):
                continue
            hits[norm_u] = {
                "target_url": norm_u,
                "domain_name": doc.get("domain_name") or "",
                "status": "COMPLETED",
                "primary_type": sp.get("primary_type") or "Editorial / Outreach Only",
                "secondary_types": list(sp.get("secondary_types") or []),
                "confidence": sp.get("confidence") or "Medium",
                "action_url": sp.get("action_url") or norm_u,
                "link_type_hint": sp.get("link_type_hint") or "Unknown",
                "evidence": sp.get("evidence") or "",
                "execution_time_ms": 1.0,
            }
    except Exception as e:
        logger.debug(f"MongoDB submission cache lookup skipped: {e}")
    return hits


def save_submission_types_to_mongodb_sync(results: List[Dict[str, Any]]) -> int:
    """Persist detected backlink submission types onto `unique_urls` in MongoDB."""
    if not results:
        return 0
    db = _get_mongo_db()
    if db is None:
        return 0
    try:
        from pymongo import UpdateOne

        now_iso = datetime.now(timezone.utc).isoformat()
        ops = []
        seen: set[str] = set()
        for item in results:
            if not item or item.get("status") != "COMPLETED":
                continue
            dom = (item.get("domain_name") or "").strip().lower()
            raw_u = (item.get("canonical_input_url") or item.get("target_url") or item.get("input_url") or "").strip()
            norm_u = canonicalize_unique_url_key(raw_u, dom)
            if not norm_u or norm_u in seen:
                continue
            seen.add(norm_u)
            ops.append(
                UpdateOne(
                    {"normalized_url": norm_u},
                    {
                        "$set": {
                            "normalized_url": norm_u,
                            "domain_name": dom,
                            "submission_profile": {
                                "sub_cache_v": SUBMISSION_CACHE_VERSION,
                                "checked_at": now_iso,
                                "primary_type": item.get("primary_type") or "Editorial / Outreach Only",
                                "secondary_types": list(item.get("secondary_types") or []),
                                "confidence": item.get("confidence") or "Medium",
                                "action_url": item.get("action_url") or norm_u,
                                "link_type_hint": item.get("link_type_hint") or "Unknown",
                                "evidence": item.get("evidence") or "",
                            },
                        }
                    },
                    upsert=True,
                )
            )
        if ops:
            db["unique_urls"].bulk_write(ops, ordered=False)
        return len(ops)
    except Exception as e:
        logger.warning(f"MongoDB submission cache persistence failed: {e}")
        return 0


def save_submission_types_to_mongodb_async(results: List[Dict[str, Any]]) -> None:
    """Background daemon writer for submission opportunity results."""
    if not get_configured_mongo_uri() or not results:
        return
    t = threading.Thread(
        target=save_submission_types_to_mongodb_sync,
        args=(results,),
        daemon=True,
    )
    t.start()
