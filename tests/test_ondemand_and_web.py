"""
LinkPilot AI — Automated Test Suite for On-Demand Single-URL Fetcher,
Mini-Crawler, and Interactive Web UI / REST API.
tests/test_ondemand_and_web.py
"""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Dict
import urllib.request
import urllib.error

import httpx
import pytest
from typer.testing import CliRunner

from app.authority.ondemand import (
    OnDemandAuthorityAnalyzer,
    check_url_da_pa,
    normalize_user_target,
)
from app.commands.cli import app as cli_app
from app.web.server import handle_web_request
from tests.governance.test_database_integrity import DATABASE_LINEAGE


runner = CliRunner()


def compute_db_sha256(path: str = "./data/linkpilot.db") -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            sha.update(chunk)
    return sha.hexdigest()


# ==============================================================================
# 1. URL NORMALIZATION & TARGET RESOLUTION TESTS
# ==============================================================================

def test_normalize_user_target_variants():
    """OD-01: Verify bare domains, subdomains, and full URLs normalize deterministically."""
    t_url, t_key, r_url, dom = normalize_user_target("WWW.ZONIRAZ.COM")
    assert dom == "zoniraz.com"
    assert t_url == "https://www.zoniraz.com/"
    assert r_url == "https://www.zoniraz.com/"

    t_url2, _, r_url2, dom2 = normalize_user_target("https://blog.example.co.uk/articles/seo-guide?utm_source=x#top")
    assert dom2 == "example.co.uk"
    assert "articles/seo-guide" in t_url2
    assert r_url2 == "https://blog.example.co.uk/"

    with pytest.raises(ValueError):
        normalize_user_target("   ")


# ==============================================================================
# 2. ON-DEMAND MINI-CRAWLER & ARCHIVE INTEGRATION (MOCK HTTP TRANSPORT)
# ==============================================================================

def test_ondemand_live_mini_crawler_and_archive_scoring():
    """
    OD-02: Verify full live HTML mini-crawl + Wayback CDX archive integration +
    LP-PA and LP-DA mathematical calculation for an arbitrary external website.
    """
    pages_html: Dict[str, str] = {
        "https://acme-analytics.io/": """
            <!DOCTYPE html>
            <html lang="en">
            <head>
                <title>Acme Analytics — Enterprise Search Telemetry</title>
                <meta name="description" content="Real-time graph authority analytics." />
                <link rel="canonical" href="https://acme-analytics.io/" />
            </head>
            <body>
                <header>
                    <nav>
                        <a href="/platform">Platform</a>
                        <a href="/pricing">Pricing</a>
                        <a href="/docs">Documentation</a>
                    </nav>
                </header>
                <main>
                    <h1>Enterprise Search Telemetry</h1>
                    <article>
                        <a href="/blog/pagerank-math">PageRank Mathematics Deep Dive</a>
                        <a href="https://ietf.org/rfc/rfc3986.txt">RFC 3986 Standard</a>
                        <a href="https://partner-ads.example.net/" rel="nofollow sponsored">Sponsor</a>
                    </article>
                </main>
                <footer>
                    <a href="/about">About Us</a>
                </footer>
            </body>
            </html>
        """,
        "https://acme-analytics.io/platform": """
            <html><head><title>Platform — Acme</title></head>
            <body>
                <nav><a href="/">Home</a><a href="/docs">Docs</a></nav>
                <main><h1>Platform Architecture</h1><a href="/blog/pagerank-math">Math Guide</a></main>
            </body></html>
        """,
        "https://acme-analytics.io/pricing": """
            <html><head><title>Pricing — Acme</title></head>
            <body>
                <nav><a href="/">Home</a><a href="/platform">Platform</a></nav>
                <main><h1>Pricing Plans</h1></main>
            </body></html>
        """,
        "https://acme-analytics.io/docs": """
            <html><head><title>Docs — Acme</title></head>
            <body>
                <nav><a href="/">Home</a><a href="/platform">Platform</a></nav>
                <main><h1>Developer Documentation</h1><a href="https://github.com/acme/sdk" rel="ugc">SDK Repo</a></main>
            </body></html>
        """,
        "https://acme-analytics.io/blog/pagerank-math": """
            <html><head><title>PageRank Math — Acme</title></head>
            <body>
                <nav><a href="/">Home</a><a href="/docs">Docs</a></nav>
                <article><h1>Stationary Distributions</h1></article>
            </body></html>
        """,
    }

    wayback_cdx_payload = [
        ["timestamp", "original", "mimetype", "statuscode"],
        ["20190512100000", "https://acme-analytics.io/", "text/html", "200"],
        ["20210814120000", "https://acme-analytics.io/case-studies", "text/html", "200"],
        ["20231102153000", "https://acme-analytics.io/research-paper", "text/html", "200"],
        ["20240419091500", "https://acme-analytics.io/whitepaper", "text/html", "200"],
    ]

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if "web.archive.org/cdx/search/cdx" in url_str:
            return httpx.Response(200, json=wayback_cdx_payload)
        if url_str in pages_html:
            return httpx.Response(
                200,
                text=pages_html[url_str],
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        return httpx.Response(404, text="Not Found")

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))

    analyzer = OnDemandAuthorityAnalyzer(
        db_path="./data/linkpilot.db",
        max_internal_pages=5,
        enable_live_crawl=True,
        enable_archive_lookup=True,
        http_client=mock_client,
    )
    report = analyzer.analyze("https://acme-analytics.io/")

    assert report.status == "COMPLETED"
    assert report.domain_name == "acme-analytics.io"
    assert 15.0 <= report.lp_da_display <= 95.0
    assert 15.0 <= report.target_pa_display <= 95.0
    assert report.level1_audit_passed is True
    assert report.scored_pages_count >= 6
    assert report.pages_crawled_live >= 4
    assert report.pages_from_archives >= 2
    assert report.earliest_archive_year == 2019
    assert report.target_title == "Acme Analytics — Enterprise Search Telemetry"
    assert "Enterprise Search Telemetry" in report.target_h1_headings
    assert report.internal_links_count >= 8
    assert report.external_outbound_links_count >= 2
    assert report.nofollow_links_count + report.sponsored_links_count >= 1
    assert report.ugc_links_count >= 1
    assert len(report.top_constituent_pages) == report.scored_pages_count


# ==============================================================================
# 3. LOCAL DATABASE GRAPH & SUBPAGE PA vs DOMAIN DA CONSISTENCY
# ==============================================================================

def test_ondemand_local_db_domain_and_subpage_differentiation():
    """
    OD-03: Verify checking root URL vs internal subpage on zoniraz.com yields
    Moz-calibrated Domain Authority (DA ~ 11.0, filtering out synthetic Phase-1A mock fixtures)
    while accurately differentiating Page Authority (Homepage PA > Subpage PA).
    """
    root_rep = check_url_da_pa(
        "https://www.zoniraz.com/",
        enable_live_crawl=False,
        enable_archive_lookup=False,
    )
    assert root_rep.status == "COMPLETED"
    assert root_rep.domain_name == "zoniraz.com"
    assert root_rep.scored_pages_count == 115
    assert 8.0 <= root_rep.lp_da_display <= 15.0
    assert 15.0 <= root_rep.target_pa_display <= 25.0
    assert root_rep.target_page_rank_on_domain == 1
    assert root_rep.level1_audit_passed is True

    # Pick a lower-ranked constituent page from the domain
    subpage_url = root_rep.top_constituent_pages[-1]["normalized_url"]
    sub_rep = check_url_da_pa(
        subpage_url,
        enable_live_crawl=False,
        enable_archive_lookup=False,
    )
    assert sub_rep.status == "COMPLETED"
    assert sub_rep.domain_name == "zoniraz.com"
    assert sub_rep.lp_da_display == root_rep.lp_da_display
    # Root page PA should be strictly higher than a leaf subpage PA
    assert root_rep.target_pa_display > sub_rep.target_pa_display
    assert sub_rep.target_page_rank_on_domain > 1


def test_ondemand_monotonicity_across_site_profiles():
    """
    OD-04: Verify Moz-calibrated authority monotonicity across global tiers:
      github.com (DA 96) > arxiv.org (DA 91) > commoncrawl.org (DA 68) >
      zoniraz.com (DA 11) > brand-new-unindexed-test.io (DA 2).
    """
    rep_flagship = check_url_da_pa("github.com", enable_live_crawl=False, enable_archive_lookup=False)
    rep_academic = check_url_da_pa("arxiv.org", enable_live_crawl=False, enable_archive_lookup=False)
    rep_mid = check_url_da_pa("commoncrawl.org", enable_live_crawl=False, enable_archive_lookup=False)
    rep_niche = check_url_da_pa("zoniraz.com", enable_live_crawl=False, enable_archive_lookup=False)
    rep_min = check_url_da_pa("brand-new-unindexed-test.io", enable_live_crawl=False, enable_archive_lookup=False)

    assert (
        rep_flagship.lp_da_display
        > rep_academic.lp_da_display
        > rep_mid.lp_da_display
        > rep_niche.lp_da_display
        > rep_min.lp_da_display
        > 0.0
    )
    assert (
        rep_flagship.level1_audit_passed
        and rep_academic.level1_audit_passed
        and rep_mid.level1_audit_passed
        and rep_niche.level1_audit_passed
        and rep_min.level1_audit_passed
    )


def test_ondemand_moz_5factor_spam_penalty_and_page_specific_pa():
    """
    OD-08: Verify Moz 5-Factor Zero-API-Key Engine:
      - Factor 2: MozTrust score differentiation (.gov/.edu vs normal vs spam TLD)
      - Factor 4: Moz Spam Score (1%-100%) detects hyphen/digit/spam-TLD/thin-HTML/link-farm
                  signals and applies a DA/PA spam penalty
      - Factor 5: Page-specific Wayback CDX archive snapshots boost a specific subpage's PA
    """
    def mock_5factor_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "web.archive.org/cdx/search/cdx" in u:
            if "popular-tool" in u and "showNumPages=true" in u:
                return httpx.Response(200, text="15")
            if "popular-tool" in u:
                return httpx.Response(200, json=[
                    ["timestamp", "original", "mimetype", "statuscode"],
                    *[[f"20210{(i%9)+1}10120000", "https://clean-brand.org/popular-tool", "text/html", "200"] for i in range(20)],
                ])
            if "showNumPages=true" in u:
                return httpx.Response(200, text="10")
            return httpx.Response(200, json=[
                ["timestamp", "original", "mimetype", "statuscode"],
                ["20190101000000", "https://clean-brand.org/", "text/html", "200"],
                ["20200101000000", "https://clean-brand.org/popular-tool", "text/html", "200"],
                ["20210101000000", "https://clean-brand.org/quiet-page", "text/html", "200"],
            ])

        if "buy-cheap-casino-247.xyz" in u:
            # Spammy page: missing title, meta keywords present, many commercial spam outbound links
            spam_links = "".join(f"<a href='https://casino-ref-{i}.biz/'>casino payday loan free money</a>" for i in range(30))
            return httpx.Response(
                200,
                text=f"<html><head><meta name='keywords' content='casino,loan'/></head><body>{spam_links}</body></html>",
                headers={"Content-Type": "text/html"},
            )

        if "clean-brand.org" in u:
            return httpx.Response(
                200,
                text="""
                <html lang="en">
                <head>
                    <title>Clean Brand Organization — Official Portal</title>
                    <meta name="description" content="Trusted open-source research and engineering tools." />
                    <link rel="canonical" href="https://clean-brand.org/" />
                    <link rel="icon" href="/favicon.ico" />
                    <link rel="apple-touch-icon" href="/apple-touch-icon.png" />
                    <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter&display=swap" />
                    <script src="https://www.googletagmanager.com/gtm.js?id=GTM-CLEAN123"></script>
                </head>
                <body>
                    <h1>Clean Brand Research Portal</h1>
                    <p><strong>Comprehensive documentation</strong> and engineering datasets for modern web analysis and link equity research.</p>
                    <p>Contact us at <a href="mailto:hello@clean-brand.org">hello@clean-brand.org</a> or <a href="tel:+1-555-234-5678">+1-555-234-5678</a>.</p>
                    <nav><a href="/popular-tool">Popular Tool</a><a href="/quiet-page">Quiet Page</a><a href="/about">About</a><a href="/contact">Contact</a></nav>
                    <footer><a href="https://github.com/clean-brand">GitHub</a><a href="https://linkedin.com/company/clean-brand">LinkedIn</a></footer>
                </body>
                </html>
                """,
                headers={"Content-Type": "text/html"},
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_5factor_handler))

    analyzer = OnDemandAuthorityAnalyzer(
        enable_live_crawl=True,
        enable_archive_lookup=True,
        http_client=mock_client,
    )

    # 1. Clean .org site vs Spammy .xyz site with identical archive baseline
    clean_rep = analyzer.analyze("https://clean-brand.org/popular-tool")
    spam_rep = analyzer.analyze("http://buy-cheap-casino-247.xyz/")

    assert clean_rep.status == "COMPLETED"
    assert spam_rep.status == "COMPLETED"
    assert clean_rep.moz_spam_signals_checked == 27
    assert spam_rep.moz_spam_signals_checked == 27
    assert len(clean_rep.moz_spam_audit) == 27
    assert len(spam_rep.moz_spam_audit) == 27
    assert clean_rep.moz_spam_risk_level == "Low"
    assert clean_rep.moz_spam_score_pct <= 10.0
    assert spam_rep.moz_spam_risk_level == "High"
    assert spam_rep.moz_spam_score_pct >= 61.0
    assert spam_rep.moz_spam_penalty >= 0.20
    assert len(spam_rep.moz_spam_flags) >= 7
    assert clean_rep.moz_trust_score > spam_rep.moz_trust_score
    assert clean_rep.lp_da_display > spam_rep.lp_da_display
    assert clean_rep.target_page_archive_snapshots == 20
    assert clean_rep.level1_audit_passed and spam_rep.level1_audit_passed


def test_ondemand_repeated_checks_zero_variance_under_transient_timeout():
    """
    OD-09: Verify that checking a domain once when Wayback/HTML succeeds and then checking
    it a second time when Wayback/HTML experiences a transient timeout/503 returns the
    EXACT same DA and PA score (0.00 drift) thanks to the Monotonic Domain Signal Cache.
    """
    call_phase = {"attempt": 1}

    def flaky_network_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if call_phase["attempt"] == 1:
            if "showNumPages=true" in u:
                return httpx.Response(200, text="42")
            if "web.archive.org/cdx/search/cdx" in u:
                return httpx.Response(200, json=[
                    ["timestamp", "original", "mimetype", "statuscode"],
                    ["20180310120000", "https://steady-domain-test.org/", "text/html", "200"],
                    ["20210615120000", "https://steady-domain-test.org/features", "text/html", "200"],
                ])
            return httpx.Response(
                200,
                text="<html><head><title>Steady Domain</title></head><body><main><a href='/features'>Features</a></main></body></html>",
                headers={"Content-Type": "text/html"},
            )
        else:
            # Attempt 2: Simulate Wayback 503 timeout / rate-limit and target site 503
            return httpx.Response(503, text="Service Temporarily Unavailable")

    flaky_client = httpx.Client(transport=httpx.MockTransport(flaky_network_handler))
    analyzer = OnDemandAuthorityAnalyzer(
        enable_live_crawl=True,
        enable_archive_lookup=True,
        http_client=flaky_client,
    )

    # Check #1 (Network succeeds)
    rep1 = analyzer.analyze("https://steady-domain-test.org/")
    assert rep1.status == "COMPLETED"
    assert rep1.lp_da_display > 40.0

    # Check #2 (Network returns 503 on everything — cache must prevent score drop!)
    call_phase["attempt"] = 2
    rep2 = analyzer.analyze("https://steady-domain-test.org/")
    assert rep2.status == "COMPLETED"
    assert rep2.lp_da_display == rep1.lp_da_display
    assert rep2.target_pa_display == rep1.target_pa_display
    assert rep2.scored_pages_count == rep1.scored_pages_count


def test_ondemand_ssrf_protection():
    """OD-05: Verify SSRF guard blocks private/loopback IP targets during live crawl."""
    rep = check_url_da_pa("http://127.0.0.1:8080/private", enable_live_crawl=True, enable_archive_lookup=False)
    assert rep.status == "FAILED"
    assert "SSRF" in (rep.error_message or "")


def test_ondemand_react_vite_spa_phone_email_social_and_routes():
    """
    OD-10: Verify that client-rendered React/Vite SPA websites (like rizeworld.in)
    whose phone number ('90246 15510'), email ('hr.rizeworld@gmail.com'), social links,
    and navigation routes live inside a <script src="/assets/index-*.js"> bundle
    accurately pass S01 (Pages Found), S08 (Phone), S09 (Social Links), S10 (Email),
    and S13 (Verified Business Footprint) with a 1.0% Low Spam Score.
    """
    def spa_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "/assets/index-spa123.js" in u:
            js_code = """
            const routes = [
              { path: "/services", title: "Digital Marketing & SEO Services" },
              { path: "/portfolio", title: "Our Client Portfolio & Case Studies" },
              { path: "/locations", title: "Locations Across India" },
              { path: "/company", title: "About Rizeworld Digital Marketing Company" },
              { path: "/resources", title: "SEO Blogs, FAQs & Pricing" },
              { path: "/contact", title: "Contact Our Team Today" }
            ];
            const footerContact = {
              phone: "90246 15510",
              email: "hr.rizeworld@gmail.com",
              hq: "Alwar, Rajasthan 301001",
              socials: [
                "https://www.facebook.com/rizeworld",
                "https://www.linkedin.com/company/rizeworld",
                "https://www.instagram.com/rizeworld"
              ]
            };
            """
            return httpx.Response(200, text=js_code, headers={"Content-Type": "application/javascript"})

        return httpx.Response(
            200,
            text="""
            <!DOCTYPE html>
            <html lang="en">
            <head>
              <title>Rizeworld - Best Digital Marketing & SEO Company in India</title>
              <meta name="description" content="Rizeworld is a full-service digital marketing, SEO, web development, and paid ads company." />
              <link rel="canonical" href="https://rizeworld.in/" />
              <link rel="icon" href="/favicon.ico" />
              <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@400;700&display=swap" rel="stylesheet" />
              <script src="https://www.googletagmanager.com/gtm.js?id=GTM-RIZE"></script>
            </head>
            <body>
              <div id="root"></div>
              <script type="module" crossorigin src="/assets/index-spa123.js"></script>
            </body>
            </html>
            """,
            headers={"Content-Type": "text/html"},
        )

    spa_client = httpx.Client(transport=httpx.MockTransport(spa_handler))
    analyzer = OnDemandAuthorityAnalyzer(
        max_internal_pages=1,
        enable_live_crawl=True,
        enable_archive_lookup=False,
        http_client=spa_client,
    )
    rep = analyzer.analyze("https://rizeworld.in/")
    assert rep.status == "COMPLETED"
    audit_by_id = {item["id"]: item["status"] for item in rep.moz_spam_audit}
    assert audit_by_id["S01"] == "PASS", f"S01 should PASS, got {rep.moz_spam_audit[0]}"
    assert audit_by_id["S08"] == "PASS", "S08 (Phone Number '90246 15510') should PASS"
    assert audit_by_id["S09"] == "PASS", "S09 (Social Links) should PASS"
    assert audit_by_id["S10"] == "PASS", "S10 (Contact Email) should PASS"
    assert audit_by_id["S13"] == "PASS", "S13 (Verified Business Footprint) should PASS"
    assert rep.moz_spam_score_pct <= 2.0
    assert rep.moz_spam_risk_level == "Low"
    assert rep.scored_pages_count >= 5


# ==============================================================================
# 4. INTERACTIVE WEB UI & REST API ENDPOINT TESTS
# ==============================================================================

def test_web_ui_and_rest_api_endpoints():
    """
    OD-06: Verify LinkPilot Web UI & REST API dispatcher:
      - GET / serves the Interactive HTML Dashboard with DA & PA gauge cards
      - GET /api/health returns status ok
      - GET /api/domains lists known database domains
      - POST /api/check evaluates DA & PA and returns complete JSON telemetry
      - GET /api/check?url=... evaluates DA & PA via query string
      - GET /api/history records the evaluated domain
    """
    # 1. GET / Dashboard HTML
    code, ctype, html = handle_web_request("GET", "/", db_path="./data/linkpilot.db")
    assert code == 200
    assert "text/html" in ctype
    assert ("On-Demand Domain &amp; Page Authority Checker" in html) or ("Domain &amp; Page Authority" in html)
    assert "Domain Authority" in html
    assert "Page Authority" in html

    # 2. GET /api/health
    code, _, health = handle_web_request("GET", "/api/health", db_path="./data/linkpilot.db")
    assert code == 200
    assert health["status"] == "ok"
    assert health["algorithm_version"] == "LP-DA-v1.0.0"

    # 3. GET /api/domains
    code, _, dom_data = handle_web_request("GET", "/api/domains", db_path="./data/linkpilot.db")
    assert code == 200
    assert dom_data["count"] > 0
    domain_names = [d["domain_name"] for d in dom_data["domains"]]
    assert "zoniraz.com" in domain_names

    # 4. POST /api/check
    req_payload = json.dumps({
        "url": "https://www.zoniraz.com",
        "max_internal_pages": 3,
        "enable_live_crawl": False,
        "enable_archive_lookup": False,
    })
    code, _, report = handle_web_request("POST", "/api/check", raw_body=req_payload, db_path="./data/linkpilot.db")
    assert code == 200
    assert report["status"] == "COMPLETED"
    assert report["domain_name"] == "zoniraz.com"
    assert 8.0 <= report["lp_da_display"] <= 15.0
    assert 15.0 <= report["target_pa_display"] <= 25.0
    assert report["scored_pages_count"] == 115
    assert len(report["top_constituent_pages"]) > 0

    # 5. GET /api/check?url=commoncrawl.org
    code, _, report_cc = handle_web_request(
        "GET",
        "/api/check?url=commoncrawl.org&live_crawl=false&archive=false",
        db_path="./data/linkpilot.db",
    )
    assert code == 200
    assert report_cc["status"] == "COMPLETED"
    assert report_cc["domain_name"] == "commoncrawl.org"
    assert report_cc["scored_pages_count"] == 19

    # 6. GET /api/history
    code, _, hist = handle_web_request("GET", "/api/history", db_path="./data/linkpilot.db")
    assert code == 200
    assert hist["count"] >= 2
    assert hist["history"][0]["domain_name"] == "commoncrawl.org"

    # 7. POST /api/bulk-check (Bulk URL DA/PA/Spam Score evaluation + duplicate URL deduplication)
    bulk_req = json.dumps({
        "urls": [
            "https://www.zoniraz.com",
            "zoniraz.com",  # Duplicate canonical URL — must be deduplicated
            "https://commoncrawl.org",
            "https://www.zoniraz.com/",  # Another duplicate
        ],
        "enable_live_crawl": False,
        "enable_archive_lookup": False,
    })
    code, _, bulk_res = handle_web_request("POST", "/api/bulk-check", raw_body=bulk_req, db_path="./data/linkpilot.db")
    assert code == 200
    assert bulk_res["status"] == "COMPLETED"
    assert bulk_res["total_submitted"] == 4
    assert bulk_res["unique_evaluated"] == 2
    assert bulk_res["duplicates_skipped"] == 2
    assert len(bulk_res["results"]) == 2
    first_item = bulk_res["results"][0]
    second_item = bulk_res["results"][1]
    assert first_item["domain_name"] == "zoniraz.com"
    assert "lp_da_display" in first_item
    assert "target_pa_display" in first_item
    assert "moz_spam_score_pct" in first_item
    assert "moz_spam_risk_level" in first_item
    assert second_item["domain_name"] == "commoncrawl.org"

    # 8. Dashboard Fresh Live Check UI + POST /api/bulk-cache-check + force_refresh
    assert 'id="optForceRefresh"' in html
    assert "Fresh Live Check" in html

    cache_req = json.dumps({
        "urls": [
            "https://www.zoniraz.com",
            "zoniraz.com",
            "https://uncached-speed-check-xyz.example",
        ],
        "max_internal_pages": 5,
        "enable_live_crawl": False,
        "enable_archive_lookup": False,
    })
    code, _, cache_res = handle_web_request(
        "POST", "/api/bulk-cache-check", raw_body=cache_req, db_path="./data/linkpilot.db"
    )
    assert code == 200
    assert cache_res["status"] == "COMPLETED"
    assert cache_res["duplicates_skipped"] == 1
    assert len(cache_res["cached_results"]) >= 1
    assert "https://uncached-speed-check-xyz.example/" in cache_res["uncached_urls"]

    fresh_req = json.dumps({
        "url": "https://www.zoniraz.com",
        "max_internal_pages": 3,
        "enable_live_crawl": False,
        "enable_archive_lookup": False,
        "force_refresh": True,
    })
    code, _, fresh_res = handle_web_request(
        "POST", "/api/check", raw_body=fresh_req, db_path="./data/linkpilot.db"
    )
    assert code == 200
    assert fresh_res["status"] == "COMPLETED"
    assert fresh_res["domain_name"] == "zoniraz.com"
    assert "mongodb_configured" in health
    assert "ram_bulk_cache_size" in health
    assert "_buildBulkRowHtml" in html
    assert 'id="bulkFilterBar"' in html
    assert 'id="bulkStatHighQuality"' in html
    assert 'id="filterMinDa"' in html
    assert 'id="filterMinPa"' in html
    assert 'id="filterMaxSpam"' in html
    assert "matchesBulkCriteria" in html
    assert "exportBulkResultsCsv(true)" in html
    assert 'id="bulkDetectSubmissionBtn"' in html
    assert 'id="filterSubmissionType"' in html
    assert "detectSubmissionTypesForFiltered" in html

    # POST /api/bulk-submission-check (offline known-platform classification)
    sub_req = json.dumps({
        "urls": [
            "https://reddit.com/r/seo",
            "https://pinterest.com/rizeworld",
            "https://slideshare.net/demo",
            "https://vimeo.com/channels/seo",
            "https://ibb.co/demo123",
            "https://quora.com/profile/demo",
            "https://medium.com/@demo",
        ],
        "fetch_live": False,
    })
    code, _, sub_res = handle_web_request(
        "POST", "/api/bulk-submission-check", raw_body=sub_req, db_path="./data/linkpilot.db"
    )
    assert code == 200
    assert sub_res["status"] == "COMPLETED"
    sub_by_dom = {r["domain_name"]: r["primary_type"] for r in sub_res["results"]}
    assert sub_by_dom["reddit.com"] == "Reddit / Scoop.it"
    assert sub_by_dom["pinterest.com"] == "Pinterest / Behance"
    assert sub_by_dom["slideshare.net"] == "PDF / Doc Submission"
    assert sub_by_dom["vimeo.com"] == "Video Submission"
    assert sub_by_dom["ibb.co"] == "Image Submission"
    assert sub_by_dom["quora.com"] == "Question Answers (Q&A)"
    assert sub_by_dom["medium.com"] == "Web 2.0 Blogs"

    # Verify RAM bulk cache retains >500 entries via LRU instead of clearing at 500
    from app.web.server import _RAM_BULK_CACHE, _set_ram_bulk_cache
    for idx_cache in range(650):
        _set_ram_bulk_cache(f"https://cache-lru-{idx_cache}.example/|p5_l1_a1", 9999999.0, {"domain_name": f"cache-lru-{idx_cache}.example"})
    assert "https://cache-lru-0.example/|p5_l1_a1" in _RAM_BULK_CACHE
    assert "https://cache-lru-649.example/|p5_l1_a1" in _RAM_BULK_CACHE


def test_submission_classifier_all_18_categories():
    """Verify deterministic classification across all 18 backlink submission types + fallbacks."""
    from app.authority.submission_classifier import SUBMISSION_TYPES, classify_html_and_url

    assert len(SUBMISSION_TYPES) == 18

    cases = [
        ("https://example-profile.com/signup", "example-profile.com", "<form action='/register'><input name='username'><input type='password'><input name='website'></form>", "Profile Creation"),
        ("https://example-classifieds.com/post-ad", "example-classifieds.com", "<h1>Free Classifieds - Post An Ad</h1>", "Classifieds"),
        ("https://example-qa.com/questions", "example-qa.com", "<meta name='generator' content='Question2Answer'><p>Ask a question</p>", "Question Answers (Q&A)"),
        ("https://example-biz.com/add-business", "example-biz.com", "<form><input name='business'><input name='address'><input name='phone'><input name='website'></form>", "Business Listing"),
        ("https://example-blog.com/blog/seo-guide", "example-blog.com", "<form id='commentform' action='/wp-comments-post.php'><textarea name='comment'></textarea><input name='url'></form>", "Blog Commenting"),
        ("https://qwoted.com/sources", "qwoted.com", "", "Digital PR / HARO"),
        ("https://example-forum.com/community", "example-forum.com", "<meta name='generator' content='Discourse 3.2'><p>New Topic Post Reply</p>", "Forum Participation"),
        ("https://scoop.it/topic/seo", "scoop.it", "", "Reddit / Scoop.it"),
        ("https://example-dir.com/submit-url", "example-dir.com", "<form><input name='category'><input name='reciprocal'><input name='website'></form>", "Directory Submission"),
        ("https://behance.net/gallery/demo", "behance.net", "", "Pinterest / Behance"),
        ("https://diigo.com/bookmarks", "diigo.com", "", "Social Bookmarking"),
        ("https://example-img.com/upload-image", "example-img.com", "<form><input type='file' accept='image/png'></form>", "Image Submission"),
        ("https://example-vid.com/upload-video", "example-vid.com", "<form><input type='file' accept='video/mp4'></form>", "Video Submission"),
        ("https://articlesfactory.com/submit.html", "articlesfactory.com", "", "Article Submission"),
        ("https://visual.ly/upload", "visual.ly", "", "Infographic Submission"),
        ("https://example-docs.com/upload-document", "example-docs.com", "<form><input type='file' accept='.pdf,.ppt'></form>", "PDF / Doc Submission"),
        ("https://example-pub.com/write-for-us", "example-pub.com", "<h1>Write for Us - Guest Post Contributor Guidelines</h1>", "Guest Posting"),
        ("https://example.blogspot.com/", "blogspot.com", "", "Web 2.0 Blogs"),
    ]
    seen_cats = set()
    for url, sb, html_doc, expected in cases:
        res = classify_html_and_url(url, sb, html_text=html_doc, status_code=200, final_url=url)
        assert res["primary_type"] == expected, f"Expected {expected} for {url}, got {res}"
        seen_cats.add(res["primary_type"])

    assert seen_cats == set(SUBMISSION_TYPES)

    ed_res = classify_html_and_url("https://acme-saas.example/", "acme-saas.example", "<html><body><h1>Enterprise Cloud Software</h1><p>Pricing and features.</p></body></html>", 200)
    assert ed_res["primary_type"] == "Editorial / Outreach Only"

    prot_res = classify_html_and_url("https://locked.example/", "locked.example", "", 403)
    assert prot_res["primary_type"] == "Protected / Manual Check"


def test_footer_inside_pages():
    """Verify that inside footer subpages render with matching theme and 200 OK."""
    from app.web.pages import FOOTER_PAGES

    assert len(FOOTER_PAGES) >= 15
    assert "/authority-models" not in FOOTER_PAGES
    for path in FOOTER_PAGES:
        code, ctype, body = handle_web_request("GET", path, db_path="./data/linkpilot.db")
        assert code == 200, f"Expected 200 for {path}, got {code}"
        assert "text/html" in ctype
        assert "RIZEMETRICS" in body
        assert "curved-hero-section" in body
        assert "site-footer" in body


# ==============================================================================
# 5. CLI 'authority check' & DATABASE INVARIANCE VERIFICATION
# ==============================================================================

def test_cli_authority_check_and_db_invariance():
    """
    OD-07: Verify 'authority check' CLI command succeeds and leaves ./data/linkpilot.db
    bit-for-bit identical to DATABASE_LINEAGE['post_m5_baseline'].
    """
    sha_before = compute_db_sha256("./data/linkpilot.db")
    assert sha_before == DATABASE_LINEAGE["post_m5_baseline"]

    res = runner.invoke(
        cli_app,
        ["authority", "check", "https://www.zoniraz.com", "--no-live-crawl", "--no-archive", "--show-pages", "5"],
    )
    assert res.exit_code == 0
    assert "LinkPilot On-Demand DA / PA Report: zoniraz.com" in res.output
    assert "Domain Authority (LP-DA 0-100)" in res.output
    assert "Page Authority (LP-PA 0-100)" in res.output

    sha_after = compute_db_sha256("./data/linkpilot.db")
    assert sha_after == DATABASE_LINEAGE["post_m5_baseline"]


def test_backlink_agent_campaign_queue_and_dom_planner():
    """
    Verify Option 1 Backlink Submission Agent end-to-end:
      - Dashboard includes `#agentCampaignPanel` and `#bulkOpenAgentBtn`
      - Project Kit HTML auto-extractor parses Brand, Bio, Email, Phone, and Category
      - REST API `/api/agent/autofill-project`, `/api/agent/campaigns`, `/api/agent/next-task`,
        and `/api/agent/update-task` execute full queue lifecycle
      - Safe DOM planner maps fields accurately while strictly pausing on CAPTCHAs/Turnstile
      - `dataengine agent --help` preserves database invariance
    """
    from app.agent.dom_planner import detect_human_verification_gate, plan_form_actions
    from app.agent.project_kit import extract_project_kit_from_html

    # 1. Dashboard UI elements
    code, _, html = handle_web_request("GET", "/", db_path="./data/linkpilot.db")
    assert code == 200
    assert 'id="bulkOpenAgentBtn"' in html
    assert 'id="agentCampaignPanel"' in html
    assert "createBacklinkAgentCampaign" in html

    # 2. Project Kit HTML extraction
    sample_html = """
    <html>
      <head>
        <title>RizeWorld Digital | SEO &amp; AI Marketing Agency</title>
        <meta name="description" content="Award-winning SEO and digital marketing institute helping brands grow organic traffic." />
      </head>
      <body>
        <h1>Grow Organic Traffic With RizeWorld</h1>
        <p>RizeWorld provides practical SEO tools, digital marketing training, and ethical authority building solutions for modern businesses worldwide.</p>
        <a href="mailto:team@rizeworld.in">Email Us</a>
        <a href="tel:+919876543210">Call</a>
      </body>
    </html>
    """
    kit = extract_project_kit_from_html("https://rizeworld.in", "rizeworld.in", html_text=sample_html)
    assert kit["project_url"] == "https://rizeworld.in/"
    assert "RizeWorld" in kit["brand_name"]
    assert kit["contact_email"] == "team@rizeworld.in"
    assert kit["phone"] == "+919876543210"
    assert kit["category"] == "Marketing & SEO"

    # 3. Autofill API (offline mode)
    af_req = json.dumps({"project_url": "https://rizeworld.in", "fetch_live": False})
    code, _, af_res = handle_web_request("POST", "/api/agent/autofill-project", raw_body=af_req)
    assert code == 200
    assert af_res["status"] == "COMPLETED"
    assert af_res["project_kit"]["domain_name"] == "rizeworld.in"

    # 4. Campaign creation -> Claim task -> Update task -> Queue empty
    camp_req = json.dumps({
        "project_url": "https://rizeworld.in",
        "fetch_live": False,
        "overrides": {"brand_name": "RizeWorld", "contact_email": "seo@rizeworld.in"},
        "targets": [
            {
                "target_url": "https://about.me/",
                "domain_name": "about.me",
                "lp_da_display": 85.0,
                "target_pa_display": 72.0,
                "moz_spam_score_pct": 1.0,
            },
            {
                "target_url": "https://brownbook.net/",
                "domain_name": "brownbook.net",
                "lp_da_display": 64.0,
                "target_pa_display": 58.0,
                "moz_spam_score_pct": 3.0,
            },
        ],
    })
    code, _, camp_res = handle_web_request("POST", "/api/agent/campaigns", raw_body=camp_req)
    assert code == 200
    camp_id = camp_res["campaign_id"]
    assert camp_res["summary"]["total"] == 2
    assert camp_res["summary"]["pending"] == 2
    assert camp_res["project_kit"]["signup_password"] == "********"

    # Claim Task #1
    code, _, claim1 = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": camp_id, "worker_id": "pytest-worker"})
    )
    assert code == 200
    assert claim1["status"] == "OK"
    t1_id = claim1["task"]["task_id"]
    assert claim1["task"]["submission_type"] == "Profile Creation"
    assert claim1["project_kit"]["signup_password"] != "********"

    # Update Task #1 -> LIVE_VERIFIED
    code, _, upd1 = handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({
            "campaign_id": camp_id,
            "task_id": t1_id,
            "status": "LIVE_VERIFIED",
            "submitted_backlink_url": "https://about.me/rizeworld",
            "log_line": "Verified live profile backlink",
        }),
    )
    assert code == 200
    assert upd1["task"]["status"] == "LIVE_VERIFIED"

    # Claim Task #2 -> NEEDS_USER_ACTION
    code, _, claim2 = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": camp_id, "worker_id": "pytest-worker"})
    )
    assert claim2["status"] == "OK"
    t2_id = claim2["task"]["task_id"]
    handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({
            "campaign_id": camp_id,
            "task_id": t2_id,
            "status": "NEEDS_USER_ACTION",
            "notes": "Cloudflare Turnstile human verification detected",
        }),
    )

    # Next claim should report QUEUE_EMPTY
    code, _, claim3 = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": camp_id})
    )
    assert claim3["status"] == "QUEUE_EMPTY"

    code, _, camp_state = handle_web_request("GET", f"/api/agent/campaigns/{camp_id}")
    assert code == 200
    assert camp_state["summary"]["completed_total"] == 1
    assert camp_state["summary"]["needs_user_action"] == 1

    code, _, latest_state = handle_web_request("GET", "/api/agent/campaigns/latest")
    assert code == 200
    assert latest_state["campaign_id"] == camp_id

    # 5. Anti-bot / CAPTCHA gate guard & DOM planner verification
    assert detect_human_verification_gate('<div class="cf-turnstile"></div>', "https://ex.com", "Register")["gated"] is True
    assert detect_human_verification_gate('<div class="g-recaptcha"></div>', "https://ex.com", "Sign Up")["gated"] is True
    assert detect_human_verification_gate('<script src="https://www.google.com/recaptcha/api.js?render=xyz"></script>', "https://ex.com", "Sign Up")["gated"] is False
    assert detect_human_verification_gate("<html><body><form></form></body></html>", "https://ex.com", "Submit URL")["gated"] is False

    # OAuth modal with "Continue with Google" vs "Sign up with email" button -> clicks email button
    oauth_plan = plan_form_actions(
        {
            "page_title": "Join Platform",
            "h1": "Create Account",
            "fields": [{"selector": "#lang_sel", "tag": "select", "type": "select", "name": "hl", "label": "Language", "options": [{"value": "af", "text": "Afrikaans"}]}],
            "buttons": [
                {"selector": "#btn_google", "type": "button", "text": "Continue with Google"},
                {"selector": "#btn_email", "type": "button", "text": "Sign up with email"},
            ],
            "links": [],
        },
        project_kit=kit,
        submission_type="Profile Creation",
    )
    assert oauth_plan["mode"] == "CLICK_ELEMENT"
    assert oauth_plan["nav_selector"] == "#btn_email"

    plan = plan_form_actions(
        {
            "page_title": "Add Your Business Directory Listing",
            "h1": "Submit Business",
            "fields": [
                {"selector": "#biz_name", "tag": "input", "type": "text", "name": "business_name", "label": "Business Name"},
                {"selector": "#web_url", "tag": "input", "type": "url", "name": "website", "label": "Website URL"},
                {"selector": "#email", "tag": "input", "type": "email", "name": "email", "label": "Email"},
                {"selector": "#captcha_box", "tag": "input", "type": "text", "name": "g-recaptcha-response", "label": "Captcha"},
                {"selector": "#desc", "tag": "textarea", "type": "textarea", "name": "description", "label": "Business Description"},
                {"selector": "#agree", "tag": "input", "type": "checkbox", "name": "agree_terms", "label": "I agree to terms"},
            ],
            "buttons": [{"selector": "#submit_btn", "type": "submit", "text": "Submit Listing"}],
            "links": [],
        },
        project_kit=kit,
        submission_type="Business Listing",
    )
    assert plan["mode"] == "FILL_AND_SUBMIT"
    assert plan["submit_selector"] == "#submit_btn"
    filled_selectors = {f["selector"] for f in plan["fills"]}
    assert {"#biz_name", "#web_url", "#email", "#desc", "#agree"}.issubset(filled_selectors)
    assert "#captcha_box" not in filled_selectors

    # Pinterest <input type="date"> Birthday + BandLab 3-box DOB + Vimeo Upload trap + Google SSO wall
    pin_plan = plan_form_actions(
        {
            "page_title": "Welcome to Pinterest",
            "h1": "Welcome to Pinterest",
            "fields": [
                {"selector": "#email", "tag": "input", "type": "email", "name": "id", "label": "Email"},
                {"selector": "#password", "tag": "input", "type": "password", "name": "password", "label": "Password"},
                {"selector": "#birthdate", "tag": "input", "type": "date", "name": "birthdate", "label": "Birthday"},
            ],
            "buttons": [
                {"selector": "#cont", "type": "submit", "text": "Continue"},
                {"selector": "#goog", "type": "button", "text": "Continue with Google"},
            ],
            "links": [],
        },
        project_kit=kit,
        submission_type="Pinterest / Behance",
    )
    dob_fill = next(f for f in pin_plan["fills"] if f["selector"] == "#birthdate")
    assert dob_fill["action"] == "fill_date"
    assert dob_fill["value"] == "1995-05-15"
    assert pin_plan["submit_selector"] == "#cont"

    bl_plan = plan_form_actions(
        {
            "page_title": "BandLab Sign Up",
            "h1": "Sign Up",
            "fields": [
                {"selector": "#em", "tag": "input", "type": "email", "name": "email", "label": "Email"},
                {"selector": "#d1", "tag": "input", "type": "text", "label": "Date of birth", "maxlength": 2},
                {"selector": "#d2", "tag": "input", "type": "text", "label": "Date of birth", "maxlength": 2},
                {"selector": "#d3", "tag": "input", "type": "text", "label": "Date of birth", "maxlength": 4},
            ],
            "buttons": [{"selector": "#sub", "type": "submit", "text": "Sign up"}],
            "links": [],
        },
        project_kit=kit,
        submission_type="Profile Creation",
    )
    bl_vals = {f["selector"]: f["value"] for f in bl_plan["fills"]}
    assert bl_vals["#d1"] == "05"
    assert bl_vals["#d2"] == "15"
    assert bl_vals["#d3"] == "1995"

    vimeo_plan = plan_form_actions(
        {
            "page_title": "Join Vimeo",
            "h1": "Join",
            "fields": [],
            "buttons": [
                {"selector": "#up_btn", "type": "button", "text": "Upload from computer"},
                {"selector": "#join_btn", "type": "button", "text": "Join with email"},
            ],
            "links": [],
        },
        project_kit=kit,
        submission_type="Video Submission",
    )
    assert vimeo_plan["nav_selector"] == "#join_btn"

    sso_gate = detect_human_verification_gate("", "https://accounts.google.com/v3/signin/challenge/pwd", "Sign in - Google Accounts")
    assert sso_gate["gated"] is True
    assert sso_gate["gate_type"] == "SSO_LOGIN_WALL"

    code, _, reset_res = handle_web_request("POST", "/api/agent/reset-tasks", raw_body=json.dumps({"campaign_id": camp_id}))
    assert code == 200
    assert reset_res["reset_count"] == 1

    # 5b. Dedicated Login vs Signup Classification, Confirm Password, Form-Scoped Submit & Auth Switching
    from app.agent.dom_planner import classify_auth_screen, is_logged_in_screen
    from app.agent.runner import _apply_credential_overrides

    override_kit = _apply_credential_overrides(kit, email_override="mylogin@gmail.com", password_override="CustomPwd@2026")
    assert override_kit["contact_email"] == "mylogin@gmail.com"
    assert override_kit["signup_password"] == "CustomPwd@2026"

    login_dom = {
        "page_title": "Log in to Your Account",
        "h1": "Sign In",
        "fields": [
            {"selector": "#top_search", "form_idx": 0, "tag": "input", "type": "search", "name": "q"},
            {"selector": "#login_email", "form_idx": 1, "tag": "input", "type": "email", "autocomplete": "email", "name": "email"},
            {"selector": "#login_pwd", "form_idx": 1, "tag": "input", "type": "password", "autocomplete": "current-password", "name": "password"},
        ],
        "buttons": [
            {"selector": "#nav_get_started", "form_idx": 0, "type": "button", "text": "Continue as Guest"},
            {"selector": "#login_btn", "form_idx": 1, "type": "submit", "text": "Log In"},
        ],
        "links": [
            {"selector": "#reg_lnk", "href": "/register", "text": "Create an account"},
        ],
    }
    assert classify_auth_screen(login_dom, "https://example.com/login") == "LOGIN"
    login_plan = plan_form_actions(login_dom, project_kit=override_kit, submission_type="Profile Creation", page_url="https://example.com/login")
    assert login_plan["auth_screen"] == "LOGIN"
    assert login_plan["submit_selector"] == "#login_btn"
    login_vals = {f["selector"]: f["value"] for f in login_plan["fills"]}
    assert login_vals["#login_email"] == "mylogin@gmail.com"
    assert login_vals["#login_pwd"] == "CustomPwd@2026"

    # Signup form with confirm password & custom role="checkbox"
    signup_dom = {
        "page_title": "Create Account - Join",
        "h1": "Sign Up",
        "fields": [
            {"selector": "#su_email", "form_idx": 0, "tag": "input", "type": "email", "autocomplete": "email"},
            {"selector": "#su_pwd1", "form_idx": 0, "tag": "input", "type": "password", "autocomplete": "new-password"},
            {"selector": "#su_pwd2", "form_idx": 0, "tag": "input", "type": "password", "name": "passconf", "placeholder": "Confirm password"},
            {"selector": "#su_terms", "form_idx": 0, "tag": "button", "role": "checkbox", "type": "checkbox", "label": "I agree to terms", "required": True},
        ],
        "buttons": [
            {"selector": "#su_submit", "form_idx": 0, "type": "submit", "text": "Create Account"},
        ],
        "links": [
            {"selector": "#to_login", "href": "/login", "text": "Already have an account? Log in"},
        ],
    }
    assert classify_auth_screen(signup_dom, "https://example.com/register") == "SIGNUP"
    su_plan = plan_form_actions(signup_dom, project_kit=override_kit, submission_type="Profile Creation", page_url="https://example.com/register")
    su_vals = {f["selector"]: f["value"] for f in su_plan["fills"]}
    assert su_vals["#su_email"] == "mylogin@gmail.com"
    assert su_vals["#su_pwd1"] == "CustomPwd@2026"
    assert su_vals["#su_pwd2"] == "CustomPwd@2026"
    assert su_vals["#su_terms"] == "true"
    assert su_plan["submit_selector"] == "#su_submit"

    # Signup -> Login auto-switch directive
    switch_login = plan_form_actions(signup_dom, project_kit=override_kit, submission_type="Profile Creation", force_auth_switch="TO_LOGIN")
    assert switch_login["mode"] == "CLICK_ELEMENT"
    assert switch_login["nav_selector"] == "#to_login"

    # Login -> Signup auto-switch directive
    switch_signup = plan_form_actions(login_dom, project_kit=override_kit, submission_type="Profile Creation", force_auth_switch="TO_SIGNUP")
    assert switch_signup["mode"] == "CLICK_ELEMENT"
    assert switch_signup["nav_selector"] == "#reg_lnk"

    # Logged-in detection
    logged_in_dom = {
        "page_title": "Member Dashboard",
        "h1": "Welcome",
        "fields": [],
        "buttons": [{"selector": "#logout_btn", "text": "Log Out"}],
        "links": [{"selector": "#edit_prof", "href": "/settings/profile", "text": "Edit Profile"}],
    }
    assert is_logged_in_screen(logged_in_dom, "https://example.com/dashboard") is True

    # 6. CLI `agent --help` DB invariance
    sha_b = compute_db_sha256("./data/linkpilot.db")
    cli_res = runner.invoke(cli_app, ["agent", "--help"])
    assert cli_res.exit_code == 0
    assert "run" in cli_res.output
    assert "test-auth" in cli_res.output
    assert compute_db_sha256("./data/linkpilot.db") == sha_b


def test_audit_six_gap_fixes_regression(monkeypatch):
    """
    Regression coverage for all 6 audit fixes:
    1) S26 word-boundary check (socialistener.com must not match 'cialis').
    2) S12 + S17 meta-keywords weight de-duplication (clean site stays Low Spam).
    3) Scheme typo auto-repair ('ttps://' -> 'https://') in normalize & bulk parser.
    4) Multi-tenant subdomain PA isolation (subdomains do not inherit platform ~99 PA).
    5) Root vs subpage DA invariance under root timeout / subpage outlink diff + PA >= 1.0 floor.
    6) Known URL shortlink (qr.ae) 302 resolution to destination domain (quora.com).
    """
    from app.authority.ondemand import CrawledPageSummary, compute_moz_spam_score
    from app.web.server import extract_clean_bulk_tokens

    # 1. S26 word-boundary check: socialistener.com vs buy-cialis-online.com
    _, _, _, clean_flags, _ = compute_moz_spam_score(
        site_boundary="socialistener.com",
        target_url="https://socialistener.com/",
        target_summary=None,
        internal_links=[],
        external_links=[],
        archive_snapshots=50,
        domain_age_years=6,
        discovered_pages_count=5,
    )
    assert not any("[S26]" in f for f in clean_flags)

    _, _, _, toxic_flags, _ = compute_moz_spam_score(
        site_boundary="buy-cialis-online.com",
        target_url="https://buy-cialis-online.com/",
        target_summary=None,
        internal_links=[],
        external_links=[],
        archive_snapshots=50,
        domain_age_years=6,
        discovered_pages_count=5,
    )
    assert any("[S26]" in f for f in toxic_flags)

    # 2. S12 + S17 meta-keywords de-duplication: clean site with long meta keywords stays Low Spam
    meta_kw_summary = CrawledPageSummary(
        url="https://clean-directory.org/",
        normalized_url="https://clean-directory.org/",
        domain="clean-directory.org",
        http_status=200,
        title="Clean Business Directory for Local Verified Listings",
        meta_description="Verified clean business directory with structured categories, reviews, and editorial listings across major cities.",
        canonical_url="https://clean-directory.org/",
        visible_word_count=650,
        has_meta_keywords=True,
        meta_keywords_len=140,
        has_gtm=True,
        has_font_api=True,
        has_fb_pixel=True,
        has_doubleclick=True,
        has_favicon=True,
        has_apple_touch_icon=True,
        has_phone=True,
        has_email=True,
        has_social_links=True,
        html_bytes=22000,
    )
    kw_pct, _, _, kw_flags, _ = compute_moz_spam_score(
        site_boundary="clean-directory.org",
        target_url="https://clean-directory.org/",
        target_summary=meta_kw_summary,
        internal_links=[],
        external_links=[],
        archive_snapshots=120,
        domain_age_years=8,
        discovered_pages_count=6,
    )
    assert any("[S12]" in f for f in kw_flags)
    assert any("[S17]" in f for f in kw_flags)
    assert kw_pct < 31.0

    # 3. Scheme typo auto-repair ('ttps://' / 'htps://')
    t_url, _, root_u, dom = normalize_user_target("ttps://FoldAds.com/")
    assert t_url == "https://foldads.com/"
    assert dom == "foldads.com"
    assert root_u == "https://foldads.com/"
    parsed_bulk = extract_clean_bulk_tokens(["ttps://FoldAds.com/\nhtps://Example.com/test"])
    assert "https://FoldAds.com/" in parsed_bulk
    assert "https://Example.com/test" in parsed_bulk

    # Bypass offline DNS lookup in sandbox for MockTransport handlers in steps 4-6
    monkeypatch.setattr("app.authority.ondemand.validate_url_safety", lambda url: url)

    # 4. Multi-tenant subdomain PA isolation (mybrand.wikidot.com -> root wikidot.com)
    def multi_tenant_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "mybrand.wikidot.com" in u:
            return httpx.Response(
                200,
                text="<html><head><title>My Brand Profile</title></head><body><p>About RizeWorld Institute.</p></body></html>",
            )
        if "wikidot.com" in u:
            return httpx.Response(
                200,
                text="<html><head><title>Wikidot Home</title></head><body><a href='/features'>Features</a></body></html>",
            )
        return httpx.Response(404, text="")

    mt_client = httpx.Client(transport=httpx.MockTransport(multi_tenant_handler))
    try:
        mt_analyzer = OnDemandAuthorityAnalyzer(
            max_internal_pages=3,
            enable_live_crawl=True,
            enable_archive_lookup=False,
            persist_to_mongodb=False,
            http_client=mt_client,
        )
        mt_rep = mt_analyzer.analyze("https://mybrand.wikidot.com/")
        assert mt_rep.status == "COMPLETED"
        assert mt_rep.domain_name == "wikidot.com"
        assert mt_rep.root_url == "https://wikidot.com/"
        assert mt_rep.lp_da_display > 80.0
        assert mt_rep.target_pa_display >= 1.0
        assert mt_rep.target_pa_display < mt_rep.lp_da_display
    finally:
        mt_client.close()

    # 5. Root vs subpage DA invariance + PA >= 1.0 floor (when root times out on Majestic site OR subpage has noisy outlinks)
    def invar_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "penzu.com/p/noisy-subpage" in u:
            return httpx.Response(
                200,
                text=(
                    "<html><head><title>Subpage Entry</title>"
                    "<meta name='keywords' content='seo,backlinks,marketing,keywords,overflow,extra,tokens,more,long,list'>"
                    "</head><body><p>Entry content</p><a href='https://ext1.example.net'>Ext1</a>"
                    "<a href='https://ext2.example.org'>Ext2</a></body></html>"
                ),
            )
        if "penzu.com" in u:
            return httpx.Response(504, text="Gateway Timeout")
        if "invariance-check-site.org" in u:
            if u.endswith("/deep/subpage/item"):
                return httpx.Response(
                    200,
                    text=(
                        "<html><head><title>Subpage Listing</title>"
                        "<meta name='keywords' content='a,b,c,d,e,f,g,h,i,j,k,l,m,n,o,p,q,r,s,t,u,v,w,x,y,z,extra,words,here'>"
                        "</head><body><p>Listing item</p><a href='https://ext1.example.net'>Ext1</a></body></html>"
                    ),
                )
            return httpx.Response(
                200,
                text="<html><head><title>Home</title></head><body><a href='/deep/subpage/item'>Item</a></body></html>",
            )
        return httpx.Response(404, text="")

    invar_client = httpx.Client(transport=httpx.MockTransport(invar_handler))
    try:
        invar_az = OnDemandAuthorityAnalyzer(
            max_internal_pages=3,
            enable_live_crawl=True,
            enable_archive_lookup=False,
            persist_to_mongodb=False,
            http_client=invar_client,
        )
        pz_root = invar_az.analyze("https://penzu.com/")
        pz_sub = invar_az.analyze("https://penzu.com/p/noisy-subpage")
        assert pz_root.status == "COMPLETED"
        assert pz_sub.status == "COMPLETED"
        assert pz_root.lp_da_display == pz_sub.lp_da_display

        root_rep = invar_az.analyze("https://invariance-check-site.org/")
        sub_rep = invar_az.analyze("https://invariance-check-site.org/deep/subpage/item")
        assert root_rep.status == "COMPLETED"
        assert sub_rep.status == "COMPLETED"
        assert root_rep.lp_da_display == sub_rep.lp_da_display
        assert root_rep.target_pa_display >= 1.0
        assert sub_rep.target_pa_display >= 1.0
    finally:
        invar_client.close()

    # 6. Shortlink (qr.ae) resolution to destination domain (quora.com)
    def shortlink_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "qr.ae/pF4TSE" in u:
            return httpx.Response(302, headers={"location": "https://www.quora.com/profile/Test-User"})
        if "quora.com" in u:
            return httpx.Response(200, text="<html><head><title>Quora Profile</title></head><body><h1>Test User</h1></body></html>")
        return httpx.Response(404, text="")

    sl_client = httpx.Client(transport=httpx.MockTransport(shortlink_handler))
    try:
        sl_az = OnDemandAuthorityAnalyzer(
            max_internal_pages=3,
            enable_live_crawl=True,
            enable_archive_lookup=False,
            persist_to_mongodb=False,
            http_client=sl_client,
        )
        sl_rep = sl_az.analyze("https://qr.ae/pF4TSE")
        assert sl_rep.status == "COMPLETED"
        assert sl_rep.domain_name == "quora.com"
        assert sl_rep.lp_da_display >= 90.0
    finally:
        sl_client.close()
