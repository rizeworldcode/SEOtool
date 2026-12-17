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


def test_backlink_agent_campaign_queue_and_dom_planner(monkeypatch):
    """
    Verify Option 1 Backlink Submission Agent end-to-end:
      - Dashboard includes `#agentCampaignPanel` and `#bulkOpenAgentBtn`
      - Project Kit HTML auto-extractor parses Brand, Bio, Email, Phone, and Category
      - REST API `/api/agent/autofill-project`, `/api/agent/campaigns`, `/api/agent/next-task`,
        and `/api/agent/update-task` execute full queue lifecycle
      - Safe DOM planner maps fields accurately while strictly pausing on CAPTCHAs/Turnstile
      - `dataengine agent --help` preserves database invariance
    """
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "unit-test-strong-master-key-32-bytes-ok!")
    monkeypatch.setenv("LINKPILOT_AGENT_API_TOKEN", "unit-test-agent-api-token-secure")
    auth_hdr = {"Authorization": "Bearer unit-test-agent-api-token-secure"}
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
    code, _, af_res = handle_web_request("POST", "/api/agent/autofill-project", raw_body=af_req, headers=auth_hdr)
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
    code, _, camp_res = handle_web_request("POST", "/api/agent/campaigns", raw_body=camp_req, headers=auth_hdr)
    assert code == 200
    camp_id = camp_res["campaign_id"]
    assert camp_res["summary"]["total"] == 2
    assert camp_res["summary"]["pending"] == 2
    assert camp_res["project_kit"]["signup_password"] == "********"

    # Claim Task #1
    code, _, claim1 = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": camp_id, "worker_id": "pytest-worker"}), headers=auth_hdr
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
            "worker_id": "pytest-worker",
            "status": "LIVE_VERIFIED",
            "submitted_backlink_url": "https://about.me/rizeworld",
            "log_line": "Verified live profile backlink",
        }),
        headers=auth_hdr,
    )
    assert code == 200
    assert upd1["task"]["status"] == "LIVE_VERIFIED"

    # Claim Task #2 -> NEEDS_USER_ACTION
    code, _, claim2 = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": camp_id, "worker_id": "pytest-worker"}), headers=auth_hdr
    )
    assert claim2["status"] == "OK"
    t2_id = claim2["task"]["task_id"]
    handle_web_request(
        "POST",
        "/api/agent/update-task",
        raw_body=json.dumps({
            "campaign_id": camp_id,
            "task_id": t2_id,
            "worker_id": "pytest-worker",
            "status": "NEEDS_USER_ACTION",
            "notes": "Cloudflare Turnstile human verification detected",
        }),
        headers=auth_hdr,
    )

    # Next claim should report QUEUE_EMPTY
    code, _, claim3 = handle_web_request(
        "POST", "/api/agent/next-task", raw_body=json.dumps({"campaign_id": camp_id, "worker_id": "pytest-worker"}), headers=auth_hdr
    )
    assert claim3["status"] == "QUEUE_EMPTY"

    code, _, camp_state = handle_web_request("GET", f"/api/agent/campaigns/{camp_id}", headers=auth_hdr)
    assert code == 200
    assert camp_state["summary"]["completed_total"] == 1
    assert camp_state["summary"]["needs_user_action"] == 1

    code, _, latest_state = handle_web_request("GET", "/api/agent/campaigns/latest", headers=auth_hdr)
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
        project_kit={**kit, "birth_date": "1995-05-15"},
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
        project_kit={**kit, "authorize_terms_consent": True},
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
        project_kit={**kit, "birth_date": "1995-05-15"},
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
        project_kit={**kit, "birth_date": "1995-05-15"},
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

    code, _, reset_res = handle_web_request("POST", "/api/agent/reset-tasks", raw_body=json.dumps({"campaign_id": camp_id}), headers=auth_hdr)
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
    su_plan = plan_form_actions(signup_dom, project_kit={**override_kit, "authorize_terms_consent": True}, submission_type="Profile Creation", page_url="https://example.com/register")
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


def test_agent_auth_hardening_and_manual_gate_resume():
    """
    Verify auth CTA noise filtering, field safety (no 'storage'->'age', no search 'keywords',
    no newsletter AUTH_EMAIL_STEP), CAPTCHA/OTP auto-resume gate polling, and direct auth probing.
    """
    from app.agent.dom_planner import (
        classify_auth_screen,
        detect_human_verification_gate,
        plan_form_actions,
    )
    from app.agent.runner import _probe_direct_auth_url, _wait_or_prompt_on_gate

    kit = {
        "project_url": "https://rizemetricstool.com/",
        "domain_name": "rizemetricstool.com",
        "brand_name": "Rize Metrics",
        "username": "rizemetrics",
        "contact_email": "rizemetricstool@gmail.com",
        "signup_password": "TestPassword@2026",
        "short_bio": "SEO metrics platform",
        "long_description": "Rize Metrics backlink and domain analyzer.",
        "category": "Software",
        "anchor_keywords": ["seo metrics", "domain authority"],
    }

    # 1. Word-boundary & noise filtering on Editorial / Outreach Only landing pages
    noisy_landing = {
        "page_title": "Home",
        "h1": "Welcome",
        "fields": [],
        "buttons": [
            {"selector": "#careers_btn", "type": "button", "text": "Join our team!"},
            {"selector": "#blog_btn", "type": "button", "text": "Baby massage made simple: how to get started and build it into your routine"},
            {"selector": "#signin_btn", "type": "button", "text": "Sign in"},
        ],
        "links": [],
    }
    nav_plan = plan_form_actions(noisy_landing, project_kit=kit, submission_type="Editorial / Outreach Only")
    assert nav_plan["mode"] == "CLICK_ELEMENT"
    assert nav_plan["nav_selector"] == "#signin_btn"

    # 2. 'storage' / 'package' / 'message' must NOT map to 'age'
    storage_dom = {
        "page_title": "Create Account",
        "h1": "Register",
        "fields": [
            {"selector": "#em", "form_idx": 0, "tag": "input", "type": "email", "name": "email"},
            {"selector": "#pw", "form_idx": 0, "tag": "input", "type": "password", "name": "password"},
            {"selector": "#pkg", "form_idx": 0, "tag": "input", "type": "text", "name": "storage_package", "placeholder": "Storage package"},
        ],
        "buttons": [{"selector": "#reg", "form_idx": 0, "type": "submit", "text": "Register"}],
        "links": [],
    }
    st_plan = plan_form_actions(storage_dom, project_kit=kit, submission_type="Editorial / Outreach Only")
    purposes = [f["purpose"] for f in st_plan["fills"]]
    assert "age" not in purposes
    assert "email" in purposes and "password" in purposes

    # 3. Search 'keywords' box & footer newsletter must NOT be mistaken for submission/auth
    search_only_dom = {
        "page_title": "View Free Ads",
        "h1": "Classifieds",
        "fields": [
            {"selector": "#q_kw", "form_idx": 0, "tag": "input", "type": "text", "name": "keywords", "placeholder": "Search keywords..."},
        ],
        "buttons": [{"selector": "#srch", "form_idx": 0, "type": "submit", "text": "Find"}],
        "links": [{"selector": "#reg_lnk", "href": "/register", "text": "Register"}],
    }
    assert classify_auth_screen(search_only_dom, "https://viewfreeads.com/") == "LANDING"
    srch_plan = plan_form_actions(search_only_dom, project_kit=kit, submission_type="Editorial / Outreach Only")
    assert srch_plan["mode"] in ("CLICK_LINK", "CLICK_ELEMENT")
    assert srch_plan["nav_selector"] == "#reg_lnk"

    newsletter_dom = {
        "page_title": "SitePoint Articles",
        "h1": "Learn Web Dev",
        "fields": [
            {"selector": "#nl_email", "form_idx": 0, "tag": "input", "type": "email", "name": "email", "placeholder": "Enter email"},
        ],
        "buttons": [{"selector": "#nl_sub", "form_idx": 0, "type": "submit", "text": "Subscribe to Newsletter"}],
        "links": [],
    }
    assert classify_auth_screen(newsletter_dom, "https://sitepoint.com/") == "LANDING"

    # 4. Captcha solved clearing + OTP gate detection
    g_unsolved = detect_human_verification_gate(
        "", "https://example.com/register", "Sign Up",
        dom_snapshot={"visible_captcha_reason": "Google reCAPTCHA checkbox visible", "captcha_solved": False},
    )
    assert g_unsolved["gated"] is True

    g_solved = detect_human_verification_gate(
        "", "https://example.com/register", "Sign Up",
        dom_snapshot={"visible_captcha_reason": "Google reCAPTCHA checkbox visible", "captcha_solved": True, "visible_text_sample": ""},
    )
    assert g_solved["gated"] is False

    # 5. _wait_or_prompt_on_gate auto-submits once user types OTP in Chrome and resumes cleanly!
    class FakeLocator:
        def __init__(self, parent_page, sel):
            self.parent_page = parent_page
            self.sel = sel

        @property
        def first(self):
            return self

        def click(self, timeout=3000):
            self.parent_page.url = "https://example.com/dashboard"
            self.parent_page.otp_cleared = True

    class FakePage:
        def __init__(self):
            self.url = "https://example.com/verify-otp"
            self.ticks = 0
            self.otp_cleared = False

        def title(self):
            return "Dashboard" if self.otp_cleared else "Verify OTP"

        def wait_for_timeout(self, ms):
            pass

        def locator(self, sel):
            return FakeLocator(self, sel)

        def evaluate(self, js, arg=None):
            if "let hud" in str(js):
                return None
            if "visibleCaptchaReason" in str(js):
                self.ticks += 1
                if self.otp_cleared:
                    return {
                        "visible_captcha_reason": "",
                        "captcha_solved": False,
                        "has_otp_inputs": False,
                        "otp_filled_len": 0,
                        "skip_requested": False,
                        "visible_text_sample": "Welcome dashboard log out",
                        "buttons": [],
                    }
                return {
                    "visible_captcha_reason": "",
                    "captcha_solved": False,
                    "has_otp_inputs": True,
                    "otp_filled_len": 6 if self.ticks >= 2 else 0,
                    "skip_requested": False,
                    "visible_text_sample": "Enter verification code",
                    "buttons": [{"selector": "#verify_btn", "type": "submit", "text": "Verify Code"}],
                }
            return None

    fake_p = FakePage()
    otp_gate = {"gated": True, "gate_type": "OTP_OR_EMAIL_VERIFY", "reason": "OTP active"}
    res_gate = _wait_or_prompt_on_gate(fake_p, otp_gate, "Task #1", interactive=False, skip_gated=False, gate_wait_seconds=30)
    assert res_gate == "cleared"
    assert fake_p.otp_cleared is True

    # 6. Direct auth route probing discovers /register when homepage is empty
    class FakeResp:
        def __init__(self, st, url, txt):
            self.status = st
            self.url = url
            self._txt = txt

        def text(self):
            return self._txt

    class FakeReqCtx:
        def get(self, url, timeout=3000):
            if url.endswith("/register"):
                return FakeResp(200, url, "<form><input type='email'><input type='password'><button>Create Account</button></form>")
            return FakeResp(404, url, "Not Found")

    class FakeContext:
        request = FakeReqCtx()

    probed = _probe_direct_auth_url(FakeContext(), fake_p, "https://example.com/", set())
    assert probed == "https://example.com/register"


def test_agent_playbooks_imap_and_phase2_platform_routing(tmp_path, monkeypatch):
    """
    Verify per-site playbook & credential vault persistence, IMAP OTP/link extraction,
    platform-family fingerprinting (XenForo, Osclass, WordPress), and Phase-2 dashboard probing.
    """
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "unit-test-strong-master-key-32-bytes-ok!")
    from app.agent.dom_planner import detect_platform_family
    from app.agent.email_verifier import extract_otp_and_verify_link_from_text, infer_imap_host
    from app.agent.runner import _probe_post_auth_dashboard_url
    from app.agent.site_playbooks import get_site_playbook, get_verified_password, record_site_playbook

    # 1. Per-site Playbook & Credential Vault round-trip
    pb_file = str(tmp_path / "playbooks.json")
    record_site_playbook(
        "www.writeupcafe.com",
        platform_family="web2_blog",
        auth_url="https://writeupcafe.com/login/",
        profile_or_submit_url="https://writeupcafe.com/profile/settings",
        verified_email="rizemetricstool@gmail.com",
        verified_password="VerifiedPass@99",
        last_status="SUBMITTED",
        succeeded=True,
        playbook_path=pb_file,
    )
    loaded = get_site_playbook("writeupcafe.com", playbook_path=pb_file)
    assert loaded["platform_family"] == "web2_blog"
    assert loaded["auth_url"] == "https://writeupcafe.com/login/"
    assert loaded["profile_or_submit_url"] == "https://writeupcafe.com/profile/settings"
    assert loaded["success_count"] == 1
    assert get_verified_password("https://writeupcafe.com/", "rizemetricstool@gmail.com", playbook_path=pb_file) == "VerifiedPass@99"

    # 2. IMAP Host inference + OTP & Activation Link extraction
    assert infer_imap_host("rizemetricstool@gmail.com") == "imap.gmail.com"
    assert infer_imap_host("user@outlook.com") == "outlook.office365.com"

    otp_extracted = extract_otp_and_verify_link_from_text(
        subject="Verify your BandLab account (2026)",
        body_text="Welcome! Your verification code is 492817. It expires in 10 minutes.",
        body_html="<a href='https://bandlab.com/unsubscribe'>Unsubscribe</a>",
        target_domain="bandlab.com",
    )
    assert otp_extracted["otp_code"] == "492817"
    assert otp_extracted["verify_url"] is None

    link_extracted = extract_otp_and_verify_link_from_text(
        subject="Confirm your WriteUpCafe email",
        body_text="Please activate your account.",
        body_html=(
            "<a href='https://writeupcafe.com/privacy'>Privacy</a>"
            "<a href='https://writeupcafe.com/verify-email?token=abc987def'>Verify Email</a>"
        ),
        target_domain="writeupcafe.com",
    )
    assert link_extracted["verify_url"] == "https://writeupcafe.com/verify-email?token=abc987def"

    # 3. Platform-family fingerprinting & Phase-2 post-auth dashboard URL probing
    xf_snap = {
        "visible_text_sample": "Forum discussions",
        "links": [{"href": "/account/account-details"}, {"href": "/threads/seo-tips.123/"}],
    }
    assert detect_platform_family(xf_snap, "https://webmastersun.com/") == "xenforo"

    os_snap = {
        "visible_text_sample": "Publish an ad free classifieds",
        "links": [{"href": "/item/new"}],
    }
    assert detect_platform_family(os_snap, "https://freeadsonline.biz/") == "osclass"

    class FakeResp:
        def __init__(self, st, url, txt):
            self.status = st
            self.url = url
            self._txt = txt

        def text(self):
            return self._txt

    class FakeReqCtx:
        def get(self, url, timeout=3000):
            if url.endswith("/account/account-details"):
                return FakeResp(200, url, "<form><input name='website' type='url'><textarea name='about'></textarea></form>")
            return FakeResp(404, url, "Not Found")

    class FakeCtx:
        request = FakeReqCtx()

    post_url = _probe_post_auth_dashboard_url(FakeCtx(), "https://webmastersun.com/", "xenforo", set())
    assert post_url == "https://webmastersun.com/account/account-details"

    # 4. CLI `agent --help` lists save-cred & DB stays unchanged
    sha_before = compute_db_sha256("./data/linkpilot.db")
    cli_res = runner.invoke(cli_app, ["agent", "--help"])
    assert cli_res.exit_code == 0
    assert "save-cred" in cli_res.output
    assert compute_db_sha256("./data/linkpilot.db") == sha_before


def test_agent_log_fixes_classification_traps_city_and_reset_all(monkeypatch):
    """
    Verify real-log fixes:
    1) `/login` page with navbar 'Register' button stays LOGIN (never SIGNUP).
    2) support.*/Terms-of-Use, /premium/sign-up/, and #google_vignette links are filtered.
    3) `.stile/challenge/verify` and 'confirm you are not a robot' trigger human gate.
    4) `?view=selectcity` picks a city/region link to advance to post-ad form.
    5) `_probe_direct_auth_url` accepts SPA shell `/register` routes & subpage->root fallback.
    6) `reset_unfinished_agent_tasks(..., include_submitted=True)` resets SUBMITTED/SKIPPED tasks.
    """
    from app.agent.campaign_store import create_agent_campaign, reset_unfinished_agent_tasks, update_agent_task
    monkeypatch.setenv("LINKPILOT_MASTER_KEY", "unit-test-strong-master-key-32-bytes-ok!")
    from app.agent.dom_planner import classify_auth_screen, detect_human_verification_gate, plan_form_actions
    from app.agent.runner import _probe_direct_auth_url

    kit = {
        "project_url": "https://rizemetricstool.com/",
        "domain_name": "rizemetricstool.com",
        "brand_name": "Rize Metrics",
        "contact_email": "rizemetricstool@gmail.com",
        "signup_password": "TestPassword@2026",
        "city": "Delhi",
    }

    # 1. `/login` with navbar 'Register' button stays LOGIN
    slideserve_login_dom = {
        "page_title": "SlideServe Member Access",
        "h1": "Member Sign In",
        "fields": [
            {"selector": "#login_email", "form_idx": 1, "tag": "input", "type": "email", "name": "email"},
            {"selector": "#login_pwd", "form_idx": 1, "tag": "input", "type": "password", "name": "password"},
        ],
        "buttons": [
            {"selector": "#nav_reg", "form_idx": 0, "type": "button", "text": "Register"},
            {"selector": "#submit_btn", "form_idx": 1, "type": "submit", "text": "Submit"},
        ],
        "links": [],
    }
    assert classify_auth_screen(slideserve_login_dom, "https://www.slideserve.com/login") == "LOGIN"

    # 2. support.scribd.com, /premium/sign-up/, and #google_vignette are filtered
    trap_landing = {
        "page_title": "Home",
        "h1": "Home",
        "fields": [],
        "buttons": [],
        "links": [
            {"selector": "#l1", "href": "https://support.scribd.com/hc/en-us/articles/Terms-of-Use", "text": "Sign in Terms"},
            {"selector": "#l2", "href": "/premium/sign-up/", "text": "Start Free Trial Register"},
            {"selector": "#l3", "href": "https://example.com/#google_vignette", "text": "Post Free Ad"},
            {"selector": "#l4", "href": "/users/sign_up", "text": "Sign up"},
        ],
    }
    trap_plan = plan_form_actions(trap_landing, project_kit=kit, submission_type="Editorial / Outreach Only")
    assert trap_plan["nav_selector"] == "#l4"

    # 3. `.stile/challenge/verify` and text robot prompt trigger gate
    stile_gate = detect_human_verification_gate("", "https://edaboard.com/.stile/challenge/verify", "Just checking")
    assert stile_gate["gated"] is True
    assert stile_gate["gate_type"] == "ANTI_BOT"

    robot_gate = detect_human_verification_gate(
        "",
        "https://issuu.com/signin",
        "Sign in",
        dom_snapshot={
            "visible_captcha_reason": "",
            "captcha_solved": False,
            "visible_text_sample": "Please confirm you are not a robot by following the instructions below your details.",
            "validation_errors": [],
        },
    )
    assert robot_gate["gated"] is True
    assert robot_gate["gate_type"] == "CAPTCHA"

    # 4. City selector step (`?view=selectcity&targetview=post`) picks preferred city link
    city_dom = {
        "page_title": "Select City",
        "h1": "Choose City",
        "fields": [],
        "buttons": [],
        "links": [
            {"selector": "#c1", "href": "/?view=post&cityid=5", "text": "Mumbai"},
            {"selector": "#c2", "href": "/?view=post&cityid=9", "text": "Delhi"},
            {"selector": "#out", "href": "/logout", "text": "Log Out"},
        ],
    }
    city_plan = plan_form_actions(
        city_dom,
        project_kit=kit,
        submission_type="Classifieds",
        already_registered=True,
        page_url="https://www.freeclassifiedssites.com/?view=selectcity&targetview=post&cityid=0",
    )
    assert city_plan["mode"] == "CLICK_LINK"
    assert city_plan["nav_selector"] == "#c2"

    # 5. SPA `/register` & subpage->root probing
    class FakeResp:
        def __init__(self, st, url, txt):
            self.status = st
            self.url = url
            self._txt = txt

        def text(self):
            return self._txt

    class FakeSpaReq:
        def get(self, url, timeout=3000):
            if url == "https://mega.nz/":
                return FakeResp(404, url, "")
            if url == "https://mega.nz/register":
                return FakeResp(200, url, "<html><body><div id='root'></div><script src='/app.js'></script></body></html>")
            return FakeResp(404, url, "")

    class FakeSpaCtx:
        request = FakeSpaReq()

    spa_url = _probe_direct_auth_url(FakeSpaCtx(), None, "https://mega.nz/fm/xyz", set())
    assert spa_url == "https://mega.nz/register"

    # 6. `reset_unfinished_agent_tasks(..., include_submitted=True)` resets SUBMITTED & SKIPPED
    camp = create_agent_campaign(
        project_kit=kit,
        target_items=[{"target_url": "https://a.com", "domain_name": "a.com"}, {"target_url": "https://b.com", "domain_name": "b.com"}],
    )
    cid = camp["campaign_id"]
    t_ids = [t["task_id"] for t in camp["tasks"]]
    update_agent_task(cid, t_ids[0], status="SUBMITTED")
    update_agent_task(cid, t_ids[1], status="SKIPPED")
    assert reset_unfinished_agent_tasks(cid, include_submitted=False) == 0
    assert reset_unfinished_agent_tasks(cid, include_submitted=True) == 2


def test_agent_mail_wait_new_tabs_and_google_oauth_hybrid():
    """
    Verify:
    1) `_wait_for_mail_verification` waits until a new tab opens on the verified domain (from Gmail click)
       and returns the verified tab instead of advancing to the next website.
    2) `_close_extra_tabs` preserves protected previous-site tabs (`protected_pages`).
    3) `prefer_google_oauth=True` chooses 'Continue with Google' and auto-selects Google account chooser / consent
       without blocking on SSO_LOGIN_WALL when logged into Google.
    4) `_has_google_session_cookies` accurately detects Google session cookies.
    """
    from app.agent.dom_planner import detect_human_verification_gate, plan_form_actions
    from app.agent.runner import _close_extra_tabs, _has_google_session_cookies, _wait_for_mail_verification

    kit = {
        "project_url": "https://rizemetricstool.com/",
        "domain_name": "rizemetricstool.com",
        "brand_name": "Rize Metrics",
        "contact_email": "rizemetricstool@gmail.com",
        "signup_password": "TestPassword@2026",
    }

    # 1. Mail verification waits & switches to newly opened activation tab on target domain
    class FakeMailPage:
        def __init__(self, url, ctx):
            self.url = url
            self.ctx = ctx
            self.ticks = 0
            self.brought = False

        def title(self):
            return "Check Email"

        def bring_to_front(self):
            self.brought = True

        def wait_for_timeout(self, ms):
            self.ticks += 1
            if self.ticks == 2 and len(self.ctx.pages) == 1:
                self.ctx.pages.append(FakeMailPage("https://boards.straightdope.com/u/activate-account/ok", self.ctx))

        def evaluate(self, js, arg=None):
            if "let hud" in str(js):
                return None
            return {
                "visible_captcha_reason": "",
                "captcha_solved": False,
                "has_otp_inputs": False,
                "otp_filled_len": 0,
                "skip_requested": False,
                "mail_verified_clicked": False,
                "visible_text_sample": "We sent an email to confirm your account.",
                "buttons": [],
                "links": [],
                "fields": [],
            }

    class FakeContext:
        def __init__(self):
            self.pages = []
            self.closed = []

        def cookies(self, urls=None):
            return [{"name": "SID", "value": "abc"}, {"name": "SAPISID", "value": "xyz"}]

    ctx = FakeContext()
    p1 = FakeMailPage("https://boards.straightdope.com/u/account-created", ctx)
    ctx.pages.append(p1)
    outcome, verified_page = _wait_for_mail_verification(
        context=ctx,
        page=p1,
        target_domain="straightdope.com",
        auth_email="rizemetricstool@gmail.com",
        imap_password="",
        task_label="Task #27",
        skip_gated=False,
        wait_seconds=15,
    )
    assert outcome == "verified"
    assert verified_page.url == "https://boards.straightdope.com/u/activate-account/ok"
    assert verified_page.brought is True

    # 2. _close_extra_tabs preserves protected previous website tabs (never closes old site tabs)
    class TrackPage:
        def __init__(self, url):
            self.url = url
            self.was_closed = False

        def close(self):
            self.was_closed = True

    old_site_tab = TrackPage("https://dropbox.com/register")
    cur_site_tab = TrackPage("https://medium.com/")
    blank_popup = TrackPage("about:blank")
    ctx.pages = [old_site_tab, cur_site_tab, blank_popup]
    kept = _close_extra_tabs(ctx, cur_site_tab, protected_pages={old_site_tab})
    assert kept is cur_site_tab
    assert old_site_tab.was_closed is False
    assert blank_popup.was_closed is True

    # 3. Google OAuth Hybrid: prefers Google when enabled & auto-clicks account chooser without SSO block
    oauth_modal = {
        "page_title": "Join Medium",
        "h1": "Join Medium",
        "fields": [],
        "buttons": [
            {"selector": "#btn_google", "type": "button", "text": "Sign up with Google"},
            {"selector": "#btn_email", "type": "button", "text": "Sign up with email"},
        ],
        "links": [],
    }
    g_plan = plan_form_actions(oauth_modal, project_kit=kit, submission_type="Web 2.0 Blogs", prefer_google_oauth=True)
    assert g_plan["mode"] == "CLICK_ELEMENT"
    assert g_plan["nav_selector"] == "#btn_google"
    assert g_plan["auth_screen"] == "GOOGLE_OAUTH"

    chooser_dom = {
        "page_title": "Sign in - Google Accounts",
        "h1": "Choose an account",
        "fields": [],
        "buttons": [
            {"selector": "#acc_rize", "type": "button", "text": "Rize Metrics Tool rizeMetricstool@gmail.com"},
        ],
        "links": [],
    }
    chooser_gate = detect_human_verification_gate("", "https://accounts.google.com/o/oauth2/v2/auth", "Sign in - Google Accounts", dom_snapshot=chooser_dom, allow_oauth_consent=True)
    assert chooser_gate["gated"] is False
    ch_plan = plan_form_actions(chooser_dom, project_kit=kit, submission_type="Web 2.0 Blogs", page_url="https://accounts.google.com/o/oauth2/v2/auth", prefer_google_oauth=True)
    assert ch_plan["nav_selector"] == "#acc_rize"
    assert ch_plan["auth_screen"] == "GOOGLE_OAUTH_CHOOSER"

    # 4. _has_google_session_cookies detects active Google session
    assert _has_google_session_cookies(ctx) is True


def test_agent_auth_benchmark_patterns_from_live_logs():
    """
    Verify real-site auth patterns captured from live logs:
    1) OAuth callback URL containing 'accounts.google.com' in query string does NOT trigger SSO_LOGIN_WALL.
    2) Dual-form URL (`heyzine.com/admin#login`) classifies as LOGIN and scopes fills ONLY to the Login form_idx.
    3) Logged-in Account Settings (`/web/account`) with email+phone+country is SUBMISSION_FORM, NOT AUTH_EMAIL_STEP.
    4) Auth hash routes (`u.pcloud.link/#/login`) do NOT fall back to origin root `/` in `_probe_direct_auth_url`.
    """
    from app.agent.dom_planner import classify_auth_screen, detect_human_verification_gate, plan_form_actions
    from app.agent.runner import _probe_direct_auth_url

    kit = {
        "project_url": "https://rizemetricstool.com/",
        "domain_name": "rizemetricstool.com",
        "brand_name": "Rize Metrics",
        "contact_email": "rizemetricstool@gmail.com",
        "signup_password": "TestPassword@2026",
        "phone": "+919876543210",
    }

    # 1. Third-party OAuth callback URL with accounts.google.com in query param != SSO wall
    cb_gate = detect_human_verification_gate(
        "",
        "https://www.slideserve.com/auth/callback?iss=https://accounts.google.com",
        "SlideServe",
        dom_snapshot={"visible_captcha_reason": "", "captcha_solved": False, "visible_text_sample": ""},
    )
    assert cb_gate["gated"] is False

    # 2. Dual-form page (Form 0 Signup, Form 1 Login) on `#login` URL -> picks ONLY Form 1 Login!
    dual_form_dom = {
        "page_title": "Heyzine Admin",
        "h1": "Account Access",
        "fields": [
            {"selector": "#s_em", "form_idx": 0, "tag": "input", "type": "email", "name": "email"},
            {"selector": "#s_pw1", "form_idx": 0, "tag": "input", "type": "password", "name": "password", "autocomplete": "new-password"},
            {"selector": "#s_pw2", "form_idx": 0, "tag": "input", "type": "password", "name": "confirm_password"},
            {"selector": "#l_em", "form_idx": 1, "tag": "input", "type": "email", "name": "email"},
            {"selector": "#l_pw", "form_idx": 1, "tag": "input", "type": "password", "name": "password", "autocomplete": "current-password"},
        ],
        "buttons": [
            {"selector": "#s_sub", "form_idx": 0, "type": "submit", "text": "Create Account"},
            {"selector": "#l_sub", "form_idx": 1, "type": "submit", "text": "Log In"},
        ],
        "links": [],
    }
    assert classify_auth_screen(dual_form_dom, "https://heyzine.com/admin#login") == "LOGIN"
    dual_plan = plan_form_actions(dual_form_dom, project_kit=kit, submission_type="Editorial / Outreach Only", page_url="https://heyzine.com/admin#login")
    assert dual_plan["auth_screen"] == "LOGIN"
    assert [f["selector"] for f in dual_plan["fills"]] == ["#l_em", "#l_pw"]
    assert dual_plan["submit_selector"] == "#l_sub"

    # 3. Logged-in Account Settings (`/web/account`) with email+name+phone -> NOT AUTH_EMAIL_STEP
    acct_dom = {
        "page_title": "Account Settings",
        "h1": "Account",
        "fields": [
            {"selector": "#em", "form_idx": 0, "tag": "input", "type": "email", "name": "email"},
            {"selector": "#nm", "form_idx": 0, "tag": "input", "type": "text", "name": "name"},
            {"selector": "#ph", "form_idx": 0, "tag": "input", "type": "tel", "name": "phone"},
        ],
        "buttons": [{"selector": "#save_btn", "form_idx": 0, "type": "submit", "text": "Save"}],
        "links": [],
    }
    assert classify_auth_screen(acct_dom, "https://jottacloud.com/web/account") != "AUTH_EMAIL_STEP"

    # 4. Hash auth route `#/login` never probes back to `/`
    seen_req_urls = []

    class FakeReq:
        def get(self, url, timeout=3000):
            seen_req_urls.append(url)
            class R:
                status = 404
            return R()

    class FakeCtx:
        request = FakeReq()

    _probe_direct_auth_url(FakeCtx(), None, "https://u.pcloud.link/#/login", set())
    assert "https://u.pcloud.link/" not in seen_req_urls


def test_spa_contact_signals_never_false_pass_and_brand_flags_reflect_score():
    from app.authority.ondemand import CrawledPageSummary, compute_moz_spam_score

    spa_summary = CrawledPageSummary(
        url="https://spa.example/",
        normalized_url="https://spa.example/",
        domain="spa.example",
        http_status=200,
        title="OK",
        meta_description="",
        canonical_url=None,
        h1_headings=[],
        h2_headings=[],
        language="en",
        internal_out_links=0,
        external_out_links=0,
        response_time_ms=10.0,
        source_type="live_crawl",
        html_bytes=500,
        visible_text_bytes=40,
        text_to_html_ratio=0.08,
        has_phone=False,
        has_email=False,
        has_meta_keywords=True,
        meta_keywords_len=40,
        is_js_spa=True,
        visible_word_count=8,
    )
    pct, _risk, _pen, _flags, audit = compute_moz_spam_score(
        site_boundary="medium.com",
        target_url="https://medium.com/",
        target_summary=spa_summary,
        internal_links=[],
        external_links=[],
        archive_snapshots=10,
        domain_age_years=10,
        discovered_pages_count=1,
    )
    sig_map = {item["id"]: item for item in audit}
    assert sig_map["S08"]["status"] == "SKIPPED"
    assert sig_map["S10"]["status"] == "SKIPPED"
    assert pct >= 2.0


def test_penzu_style_false_positives_eliminated_and_real_subpage_contacts_detected(monkeypatch):
    import httpx
    from app.authority.ondemand import OnDemandAuthorityAnalyzer, compute_moz_spam_score

    monkeypatch.setattr("app.authority.ondemand.validate_url_safety", lambda url: url)

    # Simulated penzu.com-like HTML: contains 10-digit JS chunk IDs, "hotel:", CSS font-family,
    # OpenGraph meta tags, "/contact" link without email, "favicon" word in JS comment, and MIT author email in <script>
    penzu_like_html = """
    <!doctype html>
    <html>
      <head>
        <title>Penzu — Free Online Diary and Personal Journal</title>
        <meta name="description" content="Write privately in your free online journal and personal diary.">
        <meta property="og:title" content="Penzu Journal">
        <style>body { font-family: Arial, sans-serif; }</style>
        <script>
          /* MIT License - author@gmail.com - favicon helper */
          window.__CHUNK_ID = "9876543210";
          const cfg = { hotel: "true", range: "800-555-0199" };
        </script>
      </head>
      <body>
        <h1>Your Private Online Journal</h1>
        <p>Keep your thoughts safe and organized every day across all devices.</p>
        <a href="/features">Features</a>
        <a href="/pricing">Pricing</a>
      </body>
    </html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path in ("/", ""):
            return httpx.Response(200, headers={"content-type": "text/html"}, text=penzu_like_html)
        return httpx.Response(404, headers={"content-type": "text/html"}, text="Not found")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    analyzer = OnDemandAuthorityAnalyzer(
        enable_live_crawl=True,
        enable_archive_lookup=False,
        http_client=client,
        persist_to_mongodb=False,
    )
    fetched = analyzer._fetch_single_page("https://penzu.com/", "penzu.com", is_seed_page=True)
    assert fetched is not None
    summary, _links, _norm = fetched

    assert summary.has_phone is False
    assert summary.has_email is False
    assert summary.has_font_api is False
    assert summary.has_fb_pixel is False
    assert summary.has_favicon is False

    _pct, _risk, _pen, _flags, audit = compute_moz_spam_score(
        site_boundary="penzu.com",
        target_url="https://penzu.com/",
        target_summary=summary,
        internal_links=[],
        external_links=[],
        archive_snapshots=50,
        domain_age_years=12,
        discovered_pages_count=3,
    )
    s_map = {item["id"]: item for item in audit}
    assert s_map["S08"]["status"] == "FLAGGED"
    assert s_map["S10"]["status"] == "FLAGGED"
    assert s_map["S05"]["status"] == "FLAGGED"
    assert s_map["S18"]["status"] == "FLAGGED"
    assert s_map["S19"]["status"] == "FLAGGED"

    # Moz Benchmark Alignment:
    # 1. penzu.com real 4-flag profile (S07 DoubleClick, S08 Phone, S19 FB Pixel, S12 Meta Keywords) -> 7.0% (Moz = 7%)
    from app.authority.ondemand import CrawledPageSummary
    penzu_real_4flags = CrawledPageSummary(
        url="https://penzu.com/",
        normalized_url="https://penzu.com/",
        domain="penzu.com",
        http_status=200,
        title="Penzu — Free Online Diary and Personal Journal",
        meta_description="Write privately in your free online journal and personal diary.",
        canonical_url="https://penzu.com/",
        h1_headings=["Online Diary"],
        h2_headings=[],
        language="en",
        internal_out_links=25,
        external_out_links=4,
        response_time_ms=50.0,
        source_type="live_crawl",
        html_bytes=18000,
        visible_text_bytes=2400,
        text_to_html_ratio=0.13,
        has_font_api=True,
        has_gtm=True,
        has_doubleclick=False,
        has_phone=False,
        has_social_links=True,
        has_email=True,
        has_favicon=True,
        has_fb_pixel=False,
        has_meta_keywords=True,
        meta_keywords_len=45,
        visible_word_count=380,
    )
    penzu_pct, _, penzu_pen, penzu_flags, _ = compute_moz_spam_score(
        site_boundary="penzu.com",
        target_url="https://penzu.com/",
        target_summary=penzu_real_4flags,
        internal_links=[],
        external_links=[],
        archive_snapshots=80,
        domain_age_years=14,
        discovered_pages_count=45,
    )
    assert len(penzu_flags) == 4
    assert penzu_pct == 7.0
    assert penzu_pen == 0.0  # DA & PA remain 100% untouched

    # 2. slideshare.net real 6-trust-flag profile (S06, S07, S08, S10, S18, S19 flagged) -> 16.0% (Moz = 16%)
    slideshare_6flags = CrawledPageSummary(
        url="https://www.slideshare.net/",
        normalized_url="https://www.slideshare.net/",
        domain="slideshare.net",
        http_status=200,
        title="SlideShare | Scribd",
        meta_description="Discover, Share, and Present presentations and infographics.",
        canonical_url="https://www.slideshare.net/",
        h1_headings=["SlideShare"],
        h2_headings=[],
        language="en",
        internal_out_links=20,
        external_out_links=5,
        response_time_ms=50.0,
        source_type="live_crawl",
        html_bytes=15000,
        visible_text_bytes=1800,
        text_to_html_ratio=0.12,
        has_font_api=True,
        has_gtm=False,
        has_doubleclick=False,
        has_phone=False,
        has_social_links=True,
        has_email=False,
        has_favicon=False,
        has_fb_pixel=False,
        has_meta_keywords=False,
        meta_keywords_len=0,
        visible_word_count=300,
    )
    ss_pct, _, ss_pen, ss_flags, _ = compute_moz_spam_score(
        site_boundary="slideshare.net",
        target_url="https://www.slideshare.net/",
        target_summary=slideshare_6flags,
        internal_links=[],
        external_links=[],
        archive_snapshots=100,
        domain_age_years=16,
        discovered_pages_count=30,
    )
    assert len(ss_flags) == 6
    assert ss_pct == 16.0
    assert ss_pen == 0.0


def test_multipage_20page_normalization_bot_interstitial_rejection_and_inbound_backlink_spam(monkeypatch):
    import httpx
    from app.authority.ondemand import (
        CrawledPageSummary,
        LinkDetailEntry,
        OnDemandAuthorityAnalyzer,
        compute_moz_spam_score,
        evaluate_referring_domain_spam,
    )

    monkeypatch.setattr("app.authority.ondemand.validate_url_safety", lambda url: url)

    # 1. Fastly/CDN 'Client Challenge' interstitial (240B, HTTP 200) must be rejected (never treated as site HTML)
    challenge_html = """
    <html><head><title>Client Challenge</title></head>
    <body><p>Client Challenge A required part of this site couldn't load. This may be due to a browser
    extension, network issues, or browser settings. Please check your connection, disable any ad blockers,
    or try using a different browser.</p></body></html>
    """

    def challenge_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, text=challenge_html)

    ch_analyzer = OnDemandAuthorityAnalyzer(
        enable_live_crawl=True,
        enable_archive_lookup=False,
        http_client=httpx.Client(transport=httpx.MockTransport(challenge_handler)),
        persist_to_mongodb=False,
    )
    assert ch_analyzer._fetch_single_page("https://slideshare.net/", "slideshare.net", is_seed_page=True) is None

    # 2. 20-page CJK crawl (hatena.ne.jp: title 'はてな' = 3 Japanese chars, 306 total ext links across 20 pages)
    #    must NOT falsely flag S15, S20, S21, or S22, matching Moz = 14.0% with penalty = 0.0
    hatena_pages = [
        CrawledPageSummary(
            url=f"https://hatena.ne.jp/p{i}",
            normalized_url="https://hatena.ne.jp/" if i == 0 else f"https://hatena.ne.jp/p{i}",
            domain="hatena.ne.jp",
            http_status=200,
            title="はてな",
            meta_description="はてなブックマークはオンラインでブックマークを無料で保存できるソーシャルブックマークサービスです。",
            canonical_url="https://hatena.ne.jp/",
            internal_out_links=180,
            external_out_links=15,
            source_type="live_crawl",
            html_bytes=40000,
            visible_text_bytes=16976,
            has_font_api=False,
            has_gtm=True,
            has_doubleclick=False,
            has_phone=False,
            has_social_links=True,
            has_email=False,
            has_favicon=True,
            has_fb_pixel=False,
            has_meta_keywords=(i == 0),
            meta_keywords_len=41 if i == 0 else 0,
            visible_word_count=200,
        )
        for i in range(20)
    ]
    hatena_ext_links = [
        LinkDetailEntry(
            source_url=f"https://hatena.ne.jp/p{i % 20}",
            target_url=f"https://ext-news-{i % 80}.jp/article",
            source_domain="hatena.ne.jp",
            target_domain=f"ext-news-{i % 80}.jp",
            anchor_text="記事を読む",
            rel_attributes="dofollow",
            dom_context="article",
            is_internal=False,
            quality_weight=1.0,
            provenance="live_dom",
        )
        for i in range(306)
    ]
    hatena_int_links = [
        LinkDetailEntry(
            source_url="https://hatena.ne.jp/",
            target_url=f"https://hatena.ne.jp/p{i}",
            source_domain="hatena.ne.jp",
            target_domain="hatena.ne.jp",
            anchor_text="Entry",
            rel_attributes="dofollow",
            dom_context="main",
            is_internal=True,
            quality_weight=1.0,
            provenance="live_dom",
        )
        for i in range(300)
    ]
    h_pct, _, h_pen, h_flags, h_audit = compute_moz_spam_score(
        site_boundary="hatena.ne.jp",
        target_url="https://hatena.ne.jp/",
        target_summary=hatena_pages[0],
        internal_links=hatena_int_links,
        external_links=hatena_ext_links,
        archive_snapshots=120,
        domain_age_years=20,
        discovered_pages_count=200,
        crawled_domain_pages=hatena_pages,
    )
    h_map = {a["id"]: a["status"] for a in h_audit}
    assert h_map["S15"] == "PASS"
    assert h_map["S20"] == "PASS"
    assert h_map["S21"] == "PASS"
    assert h_map["S22"] == "PASS"
    assert h_pct == 14.0
    assert h_pen == 0.0

    # 3. Inbound Referring-Domain Spam & Suspicion Evaluation
    clean_ref_pct, clean_susp, _ = evaluate_referring_domain_spam(
        "en.wikipedia.org", "https://en.wikipedia.org/wiki/SEO", "Search engine optimization"
    )
    assert clean_ref_pct == 1.0 and clean_susp is False

    toxic_ref_pct, toxic_susp, _ = evaluate_referring_domain_spam(
        "free-casino-backlink-247.xyz",
        "http://free-casino-backlink-247.xyz/linklist",
        "best online casino payday loan bonus",
    )
    assert toxic_ref_pct >= 61.0 and toxic_susp is True

    # Target site with suspicious/high-spam inbound backlinks must flag S21 & S27 and elevate Spam Score
    clean_site_summary = CrawledPageSummary(
        url="https://nicheblog.org/",
        normalized_url="https://nicheblog.org/",
        domain="nicheblog.org",
        http_status=200,
        title="NicheBlog — Tech & Product Guides",
        meta_description="Detailed software tutorials, reviews, and practical guides for engineers.",
        canonical_url="https://nicheblog.org/",
        internal_out_links=15,
        external_out_links=4,
        source_type="live_crawl",
        html_bytes=12000,
        visible_text_bytes=2500,
        has_font_api=True,
        has_gtm=True,
        has_doubleclick=False,
        has_phone=True,
        has_social_links=True,
        has_email=True,
        has_favicon=True,
        has_fb_pixel=False,
        visible_word_count=400,
    )
    base_pct, _, base_pen, _, _ = compute_moz_spam_score(
        site_boundary="nicheblog.org",
        target_url="https://nicheblog.org/",
        target_summary=clean_site_summary,
        internal_links=[],
        external_links=[],
        archive_snapshots=35,
        domain_age_years=5,
        discovered_pages_count=12,
    )
    toxic_inbounds = [
        LinkDetailEntry(
            source_url="http://casino-backlinks-99.xyz/links",
            target_url="https://nicheblog.org/",
            source_domain="casino-backlinks-99.xyz",
            target_domain="nicheblog.org",
            anchor_text="casino payday loan bonus",
            rel_attributes="dofollow",
            dom_context="body",
            is_internal=False,
            quality_weight=1.0,
            provenance="live_web_backlink",
        ),
        LinkDetailEntry(
            source_url="http://cheap-poker-directory-77.top/dump",
            target_url="https://nicheblog.org/",
            source_domain="cheap-poker-directory-77.top",
            target_domain="nicheblog.org",
            anchor_text="viagra betting free money",
            rel_attributes="dofollow",
            dom_context="body",
            is_internal=False,
            quality_weight=1.0,
            provenance="live_web_backlink",
        ),
        LinkDetailEntry(
            source_url="https://devblog.example.com/post",
            target_url="https://nicheblog.org/",
            source_domain="devblog.example.com",
            target_domain="nicheblog.org",
            anchor_text="Niche Blog Guide",
            rel_attributes="dofollow",
            dom_context="article",
            is_internal=False,
            quality_weight=1.0,
            provenance="live_web_backlink",
        ),
    ]
    tox_pct, _, tox_pen, _, tox_audit = compute_moz_spam_score(
        site_boundary="nicheblog.org",
        target_url="https://nicheblog.org/",
        target_summary=clean_site_summary,
        internal_links=[],
        external_links=[],
        archive_snapshots=35,
        domain_age_years=5,
        discovered_pages_count=12,
        inbound_backlinks=toxic_inbounds,
    )
    tox_map = {a["id"]: a for a in tox_audit}
    assert base_pct == 1.0
    assert tox_map["S21"]["status"] == "FLAGGED"
    assert "Suspicious inbound referring sites" in tox_map["S21"]["detail"]
    assert tox_map["S27"]["status"] == "FLAGGED"
    assert tox_pct >= 14.0
    assert base_pen == 0.0 and tox_pen == 0.0  # DA & PA penalty strictly unchanged!
