"""
LinkPilot AI — Automatic Project Kit Extractor for Backlink Campaigns.
app/agent/project_kit.py

Crawls a user's target project website once (with SSRF safety) to auto-generate
structured submission fields: Brand Name, Target URL, Short Bio, Long Description,
Category, Anchor Keywords, Contact Email, NAP (Phone/Address/City/Country),
Username Handle, and Logo URL.
"""

from __future__ import annotations

import json
import re
import secrets
import string
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from loguru import logger

from app.authority.ondemand import _get_shared_safe_http_client, normalize_user_target
from app.database.mongo_store import canonicalize_unique_url_key
from app.security.ssrf_guard import SSRFSecurityViolation, validate_url_safety

CATEGORY_KEYWORD_MAP: List[tuple[str, tuple[str, ...]]] = [
    ("Marketing & SEO", ("seo", "digital marketing", "backlink", "agency", "advertising", "ppc", "social media", "branding")),
    ("Technology & SaaS", ("software", "saas", "ai", "cloud", "platform", "app", "developer", "api", "analytics", "automation", "tech")),
    ("Education & Training", ("institute", "course", "academy", "training", "learning", "school", "university", "coaching", "tutorial")),
    ("E-Commerce & Retail", ("shop", "store", "buy", "cart", "product", "fashion", "jewelry", "electronics", "delivery")),
    ("Finance & Legal", ("finance", "loan", "bank", "invest", "crypto", "insurance", "tax", "accounting", "law", "legal")),
    ("Health & Wellness", ("health", "medical", "clinic", "hospital", "doctor", "fitness", "wellness", "dental", "nutrition")),
    ("Real Estate & Home", ("real estate", "property", "home", "interior", "construction", "plumbing", "solar", "roofing")),
    ("Travel & Hospitality", ("travel", "hotel", "tour", "flight", "booking", "restaurant", "resort", "vacation")),
]


def _generate_campaign_password(length: int = 14) -> str:
    alphabet = string.ascii_letters + string.digits
    core = "".join(secrets.choice(alphabet) for _ in range(length - 2))
    return f"{core}!9"


def _derive_brand_from_domain(domain_name: str) -> str:
    base = (domain_name or "project").split(".")[0]
    cleaned = re.sub(r"[-_]+", " ", base).strip()
    return cleaned.title() if cleaned else "Brand Website"


def _infer_category(text_blob: str) -> str:
    low = text_blob.lower()
    best_cat = "Business & Services"
    best_hits = 0
    for cat, toks in CATEGORY_KEYWORD_MAP:
        hits = sum(1 for t in toks if t in low)
        if hits > best_hits:
            best_hits = hits
            best_cat = cat
    return best_cat


def _extract_top_keywords(title: str, h1s: List[str], domain_name: str) -> List[str]:
    stop = {
        "the", "and", "for", "with", "your", "from", "that", "this", "best", "home",
        "welcome", "official", "website", "online", "services", "solutions", "india",
        "com", "org", "net", "in", "io",
    }
    raw_words = re.findall(r"[a-zA-Z][a-zA-Z0-9]{2,20}", f"{title} {' '.join(h1s)}")
    seen: List[str] = []
    for w in raw_words:
        wl = w.lower()
        if wl in stop or wl in [s.lower() for s in seen]:
            continue
        seen.append(w)
        if len(seen) >= 5:
            break
    if not seen:
        seen.append(_derive_brand_from_domain(domain_name))
    return seen


def extract_project_kit_from_html(
    project_url: str,
    site_boundary: str,
    html_text: str = "",
) -> Dict[str, Any]:
    """Pure HTML -> Project Kit extractor (deterministic & safe for offline unit tests)."""
    canon_url = canonicalize_unique_url_key(project_url, site_boundary) or project_url
    default_brand = _derive_brand_from_domain(site_boundary)
    slug_base = re.sub(r"[^a-z0-9]", "", (site_boundary.split(".")[0] if site_boundary else "project").lower())[:14] or "branduser"

    brand_name = default_brand
    title_str = ""
    meta_desc = ""
    h1_list: List[str] = []
    paragraphs: List[str] = []
    found_email = ""
    found_phone = ""
    found_city = ""
    found_country = ""
    found_address = ""
    logo_url = ""

    if html_text:
        soup = None
        try:
            soup = BeautifulSoup(html_text[:350_000], "lxml")
            if soup.title and soup.title.string:
                title_str = soup.title.string.strip()

            og_site = soup.find("meta", attrs={"property": "og:site_name"})
            if og_site and og_site.get("content"):
                brand_name = og_site["content"].strip()[:60]
            elif title_str:
                split_parts = re.split(r"\s*[\|\-–—:]\s*", title_str)
                cand = split_parts[0].strip() if len(split_parts[0].strip()) <= 36 else split_parts[-1].strip()
                if 2 <= len(cand) <= 45:
                    brand_name = cand

            md_tag = soup.find("meta", attrs={"name": lambda x: x and x.lower() == "description"})
            if not md_tag:
                md_tag = soup.find("meta", attrs={"property": "og:description"})
            if md_tag and md_tag.get("content"):
                meta_desc = md_tag["content"].strip()

            og_img = soup.find("meta", attrs={"property": "og:image"})
            if og_img and og_img.get("content"):
                logo_url = urljoin(canon_url, og_img["content"].strip())

            for h1 in soup.find_all("h1")[:3]:
                txt = h1.get_text(" ", strip=True)
                if txt:
                    h1_list.append(txt)

            for p in soup.find_all("p"):
                ptxt = p.get_text(" ", strip=True)
                if 50 <= len(ptxt) <= 420 and "cookie" not in ptxt.lower() and "privacy" not in ptxt.lower():
                    paragraphs.append(ptxt)
                    if len(paragraphs) >= 3:
                        break

            for a_tag in soup.find_all("a", href=True):
                href = (a_tag.get("href") or "").strip()
                if href.lower().startswith("mailto:") and not found_email:
                    em = href[7:].split("?")[0].strip()
                    if "@" in em and "." in em:
                        found_email = em
                elif href.lower().startswith("tel:") and not found_phone:
                    ph = re.sub(r"[^\d+()\-\s]", "", href[4:]).strip()
                    if len(ph) >= 7:
                        found_phone = ph

            # Inspect JSON-LD Organization / LocalBusiness schema for NAP details
            for sc in soup.find_all("script", attrs={"type": "application/ld+json"}):
                raw_json = (sc.string or "").strip()
                if not raw_json:
                    continue
                try:
                    parsed_ld = json.loads(raw_json)
                    ld_items = parsed_ld if isinstance(parsed_ld, list) else [parsed_ld]
                    for obj in ld_items:
                        if not isinstance(obj, dict):
                            continue
                        if not found_phone and isinstance(obj.get("telephone"), str):
                            found_phone = obj["telephone"].strip()
                        addr = obj.get("address")
                        if isinstance(addr, dict):
                            found_address = found_address or str(addr.get("streetAddress") or "").strip()
                            found_city = found_city or str(addr.get("addressLocality") or "").strip()
                            found_country = found_country or str(addr.get("addressCountry") or "").strip()
                except Exception:
                    pass
        finally:
            if soup is not None:
                try:
                    soup.decompose()
                except Exception:
                    pass

    short_bio = meta_desc[:160].strip() if meta_desc else (
        f"{brand_name} ({h1_list[0][:100]})" if h1_list else f"Official website and resources from {brand_name} at {canon_url}"
    )

    if paragraphs:
        long_desc = " ".join(paragraphs)[:550].strip()
    else:
        long_desc = (
            f"{brand_name} provides trusted solutions, guides, and digital services. "
            f"{short_bio} Visit {canon_url} to explore resources and offerings."
        )[:550]

    category = _infer_category(f"{title_str} {meta_desc} {' '.join(h1_list)} {' '.join(paragraphs)}")
    keywords = _extract_top_keywords(title_str, h1_list, site_boundary)

    return {
        "project_url": canon_url,
        "domain_name": site_boundary,
        "brand_name": brand_name,
        "username": f"{slug_base}_official",
        "contact_email": found_email or f"hello@{site_boundary}" if site_boundary else "",
        "signup_password": _generate_campaign_password(),
        "category": category,
        "anchor_keywords": keywords,
        "short_bio": short_bio,
        "long_description": long_desc,
        "phone": found_phone,
        "address": found_address,
        "city": found_city,
        "country": found_country,
        "logo_url": logo_url,
    }


def build_project_kit(
    raw_url: str,
    fetch_live: bool = True,
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Crawl user's target website (when fetch_live=True) and build a complete Project Kit."""
    target_url, _tk, _root_url, site_boundary = normalize_user_target(raw_url)
    canon_url = canonicalize_unique_url_key(target_url, site_boundary) or target_url
    html_text = ""

    if fetch_live:
        try:
            validate_url_safety(canon_url)
            client = _get_shared_safe_http_client()
            resp = client.get(canon_url, timeout=4.5)
            if int(resp.status_code) < 400:
                html_text = resp.text or ""
        except SSRFSecurityViolation as exc:
            raise ValueError(f"Unsafe project URL blocked: {exc}") from exc
        except Exception as exc:
            logger.debug(f"Project kit live fetch fallback for {canon_url}: {exc}")

    kit = extract_project_kit_from_html(canon_url, site_boundary, html_text=html_text)
    if overrides and isinstance(overrides, dict):
        for k, v in overrides.items():
            if v is not None and v != "":
                kit[k] = v
    return kit
