"""
LinkPilot AI — Backlink Submission Opportunity Classifier (18-Category Engine).
app/authority/submission_classifier.py

Classifies high-quality target URLs / domains into actionable SEO backlink submission
opportunities across 18 categories without altering DA, PA, or Spam Score metrics:
  1. Profile Creation          10. Pinterest / Behance
  2. Classifieds               11. Social Bookmarking
  3. Question Answers (Q&A)    12. Image Submission
  4. Business Listing          13. Video Submission
  5. Blog Commenting           14. Article Submission
  6. Digital PR / HARO         15. Infographic Submission
  7. Forum Participation       16. PDF / Doc Submission
  8. Reddit / Scoop.it         17. Guest Posting
  9. Directory Submission      18. Web 2.0 Blogs
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from loguru import logger

from app.authority.ondemand import _get_shared_safe_http_client, normalize_user_target
from app.database.mongo_store import canonicalize_unique_url_key
from app.security.ssrf_guard import SSRFSecurityViolation, validate_url_safety

SUBMISSION_TYPES: Tuple[str, ...] = (
    "Profile Creation",
    "Classifieds",
    "Question Answers (Q&A)",
    "Business Listing",
    "Blog Commenting",
    "Digital PR / HARO",
    "Forum Participation",
    "Reddit / Scoop.it",
    "Directory Submission",
    "Pinterest / Behance",
    "Social Bookmarking",
    "Image Submission",
    "Video Submission",
    "Article Submission",
    "Infographic Submission",
    "PDF / Doc Submission",
    "Guest Posting",
    "Web 2.0 Blogs",
)

# ------------------------------------------------------------------------------
# LAYER 1: KNOWN PLATFORM DOMAIN REGISTRY
# Maps exact site boundary -> (primary_type, secondary_types, link_type_hint, action_path, reason)
# ------------------------------------------------------------------------------

KNOWN_PLATFORM_REGISTRY: Dict[str, Tuple[str, List[str], str, str, str]] = {
    # Reddit / Scoop.it
    "reddit.com": ("Reddit / Scoop.it", ["Forum Participation", "Social Bookmarking"], "Nofollow / UGC", "/submit", "Reddit community & link-sharing platform"),
    "scoop.it": ("Reddit / Scoop.it", ["Social Bookmarking", "Web 2.0 Blogs"], "Nofollow", "/signup", "Scoop.it content curation board"),
    # Pinterest / Behance
    "pinterest.com": ("Pinterest / Behance", ["Image Submission", "Infographic Submission"], "Nofollow", "/pin-builder/", "Pinterest visual bookmarking & pin board"),
    "pin.it": ("Pinterest / Behance", ["Image Submission"], "Nofollow", "/", "Pinterest short link / pin board"),
    "behance.net": ("Pinterest / Behance", ["Profile Creation", "Image Submission"], "Nofollow", "/signup", "Behance creative portfolio & image showcase"),
    # Web 2.0 Blogs
    "blogspot.com": ("Web 2.0 Blogs", ["Blog Commenting"], "Dofollow / Mixed", "/", "Blogger Web 2.0 blogging property"),
    "blogger.com": ("Web 2.0 Blogs", ["Profile Creation"], "Nofollow / Mixed", "/", "Blogger Web 2.0 platform"),
    "click4r.com": ("Web 2.0 Blogs", ["Article Submission", "Profile Creation"], "Dofollow / Mixed", "/users/register", "Click4r Web 2.0 blogging & article platform"),
    "sutori.com": ("Web 2.0 Blogs", ["Infographic Submission", "Profile Creation"], "Nofollow", "/en/signup", "Sutori interactive story & Web 2.0 platform"),
    "wordpress.com": ("Web 2.0 Blogs", ["Blog Commenting", "Profile Creation"], "Nofollow / Mixed", "/start", "WordPress.com Web 2.0 blog builder"),
    "medium.com": ("Web 2.0 Blogs", ["Article Submission", "Profile Creation"], "Nofollow", "/new-story", "Medium Web 2.0 publishing platform"),
    "tumblr.com": ("Web 2.0 Blogs", ["Social Bookmarking", "Image Submission"], "Dofollow / Nofollow", "/register", "Tumblr Web 2.0 microblogging network"),
    "weebly.com": ("Web 2.0 Blogs", ["Profile Creation"], "Dofollow / Mixed", "/signup", "Weebly Web 2.0 site & blog creator"),
    "wixsite.com": ("Web 2.0 Blogs", [], "Nofollow / Mixed", "/", "Wix Web 2.0 hosted site"),
    "sites.google.com": ("Web 2.0 Blogs", [], "Nofollow", "/", "Google Sites Web 2.0 page"),
    "hashnode.com": ("Web 2.0 Blogs", ["Article Submission", "Profile Creation"], "Nofollow", "/onboard", "Hashnode developer Web 2.0 blog"),
    "substack.com": ("Web 2.0 Blogs", ["Article Submission", "Profile Creation"], "Nofollow", "/signup", "Substack newsletter & Web 2.0 blog"),
    "strikingly.com": ("Web 2.0 Blogs", [], "Nofollow / Mixed", "/s/signup", "Strikingly Web 2.0 site builder"),
    "telegra.ph": ("Web 2.0 Blogs", ["Article Submission"], "Nofollow", "/", "Telegraph instant article/Web 2.0 publisher"),
    "livejournal.com": ("Web 2.0 Blogs", ["Blog Commenting", "Profile Creation"], "Nofollow", "/create", "LiveJournal Web 2.0 blog & community"),
    # Video Submission
    "youtube.com": ("Video Submission", ["Profile Creation"], "Nofollow", "/upload", "YouTube video upload & channel description links"),
    "youtu.be": ("Video Submission", [], "Nofollow", "/", "YouTube video sharing platform"),
    "vimeo.com": ("Video Submission", ["Profile Creation"], "Nofollow", "/join", "Vimeo video hosting & creator profile links"),
    "dailymotion.com": ("Video Submission", ["Profile Creation"], "Nofollow", "/signup", "Dailymotion video submission platform"),
    "rumble.com": ("Video Submission", ["Profile Creation"], "Nofollow", "/register", "Rumble video upload & channel links"),
    "twitch.tv": ("Video Submission", ["Profile Creation"], "Nofollow", "/signup", "Twitch video channel & bio panels"),
    # Image Submission
    "ibb.co": ("Image Submission", [], "Nofollow", "/upload", "ImgBB direct image hosting & embed sharing"),
    "imgbb.com": ("Image Submission", [], "Nofollow", "/", "ImgBB image hosting platform"),
    "imgur.com": ("Image Submission", ["Social Bookmarking"], "Nofollow", "/upload", "Imgur image upload & community gallery"),
    "flickr.com": ("Image Submission", ["Profile Creation"], "Nofollow", "/signup", "Flickr photo hosting & profile links"),
    "500px.com": ("Image Submission", ["Profile Creation"], "Nofollow", "/signup", "500px photography & portfolio submission"),
    "unsplash.com": ("Image Submission", ["Profile Creation"], "Nofollow", "/join", "Unsplash photography contribution & author bio"),
    "deviantart.com": ("Image Submission", ["Profile Creation"], "Nofollow", "/join", "DeviantArt artwork submission & creator profile"),
    "postimg.cc": ("Image Submission", [], "Nofollow", "/", "Postimages free image upload"),
    "gifyu.com": ("Image Submission", ["Profile Creation"], "Dofollow / Nofollow", "/signup", "Gifyu image hosting & creator profile"),
    # PDF / Doc Submission
    "slideshare.net": ("PDF / Doc Submission", ["Infographic Submission", "Profile Creation"], "Nofollow", "/upload", "SlideShare presentation, PDF & infographic hosting"),
    "edocr.com": ("PDF / Doc Submission", ["Profile Creation"], "Dofollow / Nofollow", "/account/register", "edocr PDF & document publishing platform"),
    "hightail.com": ("PDF / Doc Submission", ["Profile Creation"], "Nofollow", "/", "Hightail document & creative file sharing"),
    "issuu.com": ("PDF / Doc Submission", ["Profile Creation"], "Nofollow", "/signup", "Issuu digital magazine & PDF publisher"),
    "scribd.com": ("PDF / Doc Submission", ["Profile Creation"], "Nofollow", "/upload-document", "Scribd PDF & document sharing repository"),
    "calameo.com": ("PDF / Doc Submission", ["Profile Creation"], "Nofollow", "/account/create", "Calaméo interactive PDF publication platform"),
    "yumpu.com": ("PDF / Doc Submission", ["Profile Creation"], "Nofollow", "/en/account/register", "Yumpu PDF magazine & document hub"),
    "academia.edu": ("PDF / Doc Submission", ["Profile Creation"], "Nofollow", "/signup", "Academia research paper & PDF upload"),
    "docdroid.net": ("PDF / Doc Submission", [], "Nofollow", "/", "DocDroid instant PDF/document upload"),
    "4shared.com": ("PDF / Doc Submission", [], "Nofollow", "/", "4shared file & document sharing"),
    # Q&A
    "quora.com": ("Question Answers (Q&A)", ["Profile Creation", "Web 2.0 Blogs"], "Nofollow", "/", "Quora Q&A answers & space/profile bio"),
    "stackexchange.com": ("Question Answers (Q&A)", ["Profile Creation"], "Nofollow", "/users/signup", "Stack Exchange Q&A community & developer profile"),
    "stackoverflow.com": ("Question Answers (Q&A)", ["Profile Creation"], "Nofollow", "/users/signup", "Stack Overflow Q&A answers & profile URL"),
    "answers.com": ("Question Answers (Q&A)", [], "Nofollow", "/", "Answers.com Q&A community"),
    "brainly.com": ("Question Answers (Q&A)", ["Profile Creation"], "Nofollow", "/signup", "Brainly student Q&A platform"),
    # Digital PR / HARO
    "helpareporter.com": ("Digital PR / HARO", ["Guest Posting"], "Editorial / Dofollow", "/", "HARO journalist source & Digital PR queries"),
    "connectively.us": ("Digital PR / HARO", [], "Editorial / Dofollow", "/", "Connectively (HARO) Digital PR platform"),
    "qwoted.com": ("Digital PR / HARO", ["Profile Creation"], "Editorial / Dofollow", "/register", "Qwoted Digital PR & expert source pitch platform"),
    "featured.com": ("Digital PR / HARO", ["Profile Creation"], "Editorial / Dofollow", "/signup", "Featured Q&A expert quote & Digital PR network"),
    "einpresswire.com": ("Digital PR / HARO", ["Article Submission"], "Nofollow / Mixed", "/submit", "EIN Presswire press release distribution"),
    "openpr.com": ("Digital PR / HARO", ["Article Submission"], "Nofollow / Mixed", "/submit", "openPR free press release submission"),
    "prlog.org": ("Digital PR / HARO", ["Business Listing"], "Nofollow", "/add.html", "PRLog press release & newsroom submission"),
    "issuewire.com": ("Digital PR / HARO", [], "Nofollow", "/", "IssueWire PR & press release distribution"),
    # Business Listing
    "yelp.com": ("Business Listing", [], "Nofollow", "/biz_share", "Yelp local business listing & NAP directory"),
    "foursquare.com": ("Business Listing", [], "Nofollow", "/add-place", "Foursquare local venue & business listing"),
    "yellowpages.com": ("Business Listing", [], "Nofollow", "/", "YellowPages business citation directory"),
    "brownbook.net": ("Business Listing", ["Directory Submission"], "Dofollow / Nofollow", "/business/add", "Brownbook global business listing directory"),
    "hotfrog.com": ("Business Listing", ["Directory Submission"], "Nofollow", "/AddYourBusiness.aspx", "Hotfrog small business directory & citation"),
    "crunchbase.com": ("Business Listing", ["Profile Creation"], "Nofollow", "/add-new", "Crunchbase organization profile & business citation"),
    "trustpilot.com": ("Business Listing", ["Profile Creation"], "Nofollow", "/", "Trustpilot company review & domain profile"),
    "g2.com": ("Business Listing", ["Profile Creation"], "Nofollow", "/", "G2 SaaS/business software directory listing"),
    "capterra.com": ("Business Listing", [], "Nofollow", "/", "Capterra software directory listing"),
    "toplistingsite.com": ("Business Listing", ["Profile Creation", "Classifieds"], "Dofollow / Mixed", "/register.php", "Business & local profile listing portal"),
    # Classifieds
    "craigslist.org": ("Classifieds", [], "Nofollow", "/", "Craigslist local classifieds posting"),
    "locanto.com": ("Classifieds", ["Business Listing"], "Nofollow", "/post/", "Locanto free local classified ads"),
    "gumtree.com": ("Classifieds", [], "Nofollow", "/postad", "Gumtree classifieds marketplace"),
    "olx.com": ("Classifieds", [], "Nofollow", "/post", "OLX classified ads marketplace"),
    "adpost.com": ("Classifieds", ["Directory Submission"], "Nofollow / Mixed", "/", "Adpost free global classified ads"),
    "classifiedads.com": ("Classifieds", [], "Nofollow", "/post.php", "ClassifiedAds free ad posting"),
    # Social Bookmarking
    "diigo.com": ("Social Bookmarking", ["Profile Creation"], "Dofollow / Nofollow", "/sign-up", "Diigo social bookmarking & public link library"),
    "folkd.com": ("Social Bookmarking", ["Profile Creation"], "Dofollow / Nofollow", "/page/register.html", "Folkd social bookmarking submission"),
    "mix.com": ("Social Bookmarking", ["Profile Creation"], "Nofollow", "/", "Mix social content curation & bookmarking"),
    "instapaper.com": ("Social Bookmarking", ["Profile Creation"], "Nofollow", "/register", "Instapaper public link bookmarking"),
    "getpocket.com": ("Social Bookmarking", [], "Nofollow", "/signup", "Pocket social bookmarking & curation"),
    "slashdot.org": ("Social Bookmarking", ["Forum Participation"], "Nofollow", "/submission", "Slashdot tech news & story submission"),
    "pearltrees.com": ("Social Bookmarking", ["Profile Creation"], "Dofollow / Nofollow", "/", "Pearltrees visual bookmarking & collections"),
    "wakelet.com": ("Social Bookmarking", ["Profile Creation"], "Nofollow", "/signup", "Wakelet curated bookmark collections"),
    "flipboard.com": ("Social Bookmarking", ["Profile Creation", "Web 2.0 Blogs"], "Nofollow", "/signup", "Flipboard social magazine & link curation"),
    "padlet.com": ("Social Bookmarking", ["Web 2.0 Blogs", "Image Submission"], "Nofollow", "/auth/signup", "Padlet collaborative bookmark & content board"),
    "gab.com": ("Social Bookmarking", ["Profile Creation", "Forum Participation"], "Nofollow", "/auth/sign_up", "Gab social profile & link sharing"),
    # Infographic Submission
    "visual.ly": ("Infographic Submission", ["Image Submission", "Profile Creation"], "Nofollow", "/upload", "Visually infographic & data visualization showcase"),
    "infogram.com": ("Infographic Submission", ["Profile Creation"], "Nofollow", "/", "Infogram interactive infographic builder & share"),
    "piktochart.com": ("Infographic Submission", [], "Nofollow", "/", "Piktochart infographic creation & publish"),
    "venngage.com": ("Infographic Submission", [], "Nofollow", "/", "Venngage infographic showcase"),
    # Article Submission
    "ezinearticles.com": ("Article Submission", ["Guest Posting"], "Nofollow", "/", "EzineArticles public article submission directory"),
    "articlesfactory.com": ("Article Submission", [], "Dofollow / Nofollow", "/submit.html", "ArticlesFactory free article directory"),
    "sooperarticles.com": ("Article Submission", [], "Nofollow", "/submit-articles.html", "SooperArticles article submission portal"),
    # Profile Creation
    "about.me": ("Profile Creation", [], "Nofollow", "/signup", "about.me personal bio & portfolio link page"),
    "solo.to": ("Profile Creation", ["Social Bookmarking"], "Dofollow / Nofollow", "/register", "solo.to bio link & creator profile page"),
    "carrd.co": ("Profile Creation", ["Web 2.0 Blogs"], "Dofollow / Nofollow", "/signup", "Carrd one-page profile & bio builder"),
    "beacons.ai": ("Profile Creation", [], "Nofollow", "/i/signup", "Beacons creator bio link profile"),
    "bio.link": ("Profile Creation", [], "Dofollow / Nofollow", "/signup", "Bio.link profile page"),
    "bandlab.com": ("Profile Creation", ["Video Submission"], "Nofollow", "/sign-up", "BandLab creator profile & website bio links"),
    "soundcloud.com": ("Profile Creation", [], "Nofollow", "/", "SoundCloud creator profile & bio links"),
    "reverbnation.com": ("Profile Creation", [], "Nofollow", "/signup", "ReverbNation artist/brand profile"),
    "producthunt.com": ("Profile Creation", ["Directory Submission"], "Nofollow / Mixed", "/", "Product Hunt maker profile & product launch directory"),
    "f6s.com": ("Business Listing", ["Profile Creation"], "Nofollow", "/", "F6S company & founder profile directory"),
    "gravatar.com": ("Profile Creation", [], "Nofollow / Dofollow", "/", "Gravatar global profile & verified website links"),
    "linktr.ee": ("Profile Creation", ["Social Bookmarking"], "Nofollow", "/register", "Linktree bio link profile page"),
    "hubpages.com": ("Article Submission", ["Profile Creation", "Web 2.0 Blogs"], "Nofollow", "/", "HubPages user article publishing & author bio"),
    "wattpad.com": ("Profile Creation", ["Web 2.0 Blogs"], "Nofollow", "/signup", "Wattpad creator profile & bio links"),
    "goodreads.com": ("Profile Creation", ["Forum Participation"], "Nofollow", "/user/sign_up", "Goodreads member profile & reading groups"),
    "github.com": ("Profile Creation", ["PDF / Doc Submission"], "Nofollow", "/signup", "GitHub developer profile, README & repository links"),
    "gitlab.com": ("Profile Creation", [], "Nofollow", "/users/sign_up", "GitLab developer profile & project pages"),
    "dribbble.com": ("Profile Creation", ["Image Submission", "Pinterest / Behance"], "Nofollow", "/signup/new", "Dribbble design portfolio & profile URL"),
    "codepen.io": ("Profile Creation", [], "Nofollow", "/accounts/signup", "CodePen creator profile & project links"),
    "ted.com": ("Profile Creation", ["Forum Participation"], "Nofollow", "/", "TED community member profile"),
    "archive.org": ("Profile Creation", ["PDF / Doc Submission", "Video Submission"], "Nofollow", "/account/signup", "Internet Archive profile & media/PDF uploads"),
}


# ------------------------------------------------------------------------------
# LAYER 2/3 DATA-DRIVEN URL, NAVIGATION & DOM SCORING TABLES
# Each rule tuple: (category, path_tokens, body_tokens, weight)
# ------------------------------------------------------------------------------

CATEGORY_URL_AND_NAV_RULES: Tuple[Tuple[str, Tuple[str, ...], Tuple[str, ...], float], ...] = (
    (
        "Guest Posting",
        ("/write-for-us", "/guest-post", "/guest-posting", "/contribute", "/become-a-contributor", "/editorial-guidelines", "/submit-guest-post"),
        ("write for us", "guest post", "guest author", "submit an article", "contributor guidelines", "become a contributor", "pitch an article"),
        4.5,
    ),
    (
        "Article Submission",
        ("/submit-article", "/submit-articles", "/publish-article", "/article-submission", "/submit-story"),
        ("submit article", "submit your article", "publish your article", "article directory", "author bio"),
        4.0,
    ),
    (
        "Directory Submission",
        ("/submit-site", "/submit-url", "/add-url", "/directory", "/web-directory", "/link-directory", "/suggest-site"),
        ("submit site", "submit your site", "submit url", "add url", "web directory", "link directory", "reciprocal link"),
        4.2,
    ),
    (
        "Business Listing",
        ("/add-business", "/add-listing", "/claim-listing", "/business-directory", "/local-directory", "/biz/", "/company/", "/listing/"),
        ("add your business", "claim this listing", "claim listing", "business directory", "business address", "opening hours", "local business"),
        4.2,
    ),
    (
        "Classifieds",
        ("/classifieds", "/classified", "/post-ad", "/free-ads", "/post-free-ad", "/for-sale", "/buy-sell"),
        ("post free ad", "post an ad", "free classifieds", "classified ads", "buy and sell"),
        4.4,
    ),
    (
        "Forum Participation",
        ("/forum", "/forums", "/thread/", "/topic/", "/community", "/discuss", "/boards"),
        ("new topic", "post reply", "forum rules", "active threads", "powered by discourse", "powered by xenforo", "powered by phpbb", "vbulletin"),
        4.4,
    ),
    (
        "Question Answers (Q&A)",
        ("/questions", "/question/", "/ask", "/answers", "/q-and-a", "/qa/"),
        ("ask a question", "post your answer", "accepted answer", "top answers", "question2answer"),
        4.3,
    ),
    (
        "Digital PR / HARO",
        ("/press-release", "/press-releases", "/submit-press-release", "/pr-distribution", "/media-kit", "/newsroom", "/haro", "/journalist"),
        ("submit press release", "press release distribution", "media inquiries", "journalist queries", "pr submission", "distribution service"),
        4.1,
    ),
    (
        "Infographic Submission",
        ("/infographic", "/infographics", "/submit-infographic"),
        ("submit infographic", "submit your infographic", "infographic directory", "embed infographic", "embed code"),
        4.3,
    ),
    (
        "PDF / Doc Submission",
        ("/upload-document", "/documents", "/slides", "/ebooks", "/whitepapers", "/pdf/"),
        ("upload document", "upload pdf", "share presentation", "download pdf", "slide deck"),
        4.0,
    ),
    (
        "Video Submission",
        ("/upload-video", "/videos", "/watch", "/channel/"),
        ("upload video", "share video", "video channel", "embed video"),
        3.8,
    ),
    (
        "Image Submission",
        ("/upload-image", "/upload", "/gallery", "/photos", "/submit-image"),
        ("upload image", "drag and drop image", "image hosting", "direct link", "bbcode", "html embed"),
        3.6,
    ),
    (
        "Social Bookmarking",
        ("/bookmark", "/bookmarks", "/submit-link", "/bookmarks/"),
        ("social bookmarking", "submit link", "save link", "bookmark this"),
        4.0,
    ),
    (
        "Blog Commenting",
        ("/blog/", "/news/", "/post/", "/2024/", "/2025/", "/2026/"),
        ("leave a reply", "leave a comment", "post comment", "wp-comments-post", "commentform", "save my name, email, and website"),
        3.5,
    ),
    (
        "Web 2.0 Blogs",
        ("/create-blog", "/start-blog", "/write", "/new-story"),
        ("create a free blog", "start a blog", "publish your blog", "create your website"),
        3.5,
    ),
    (
        "Profile Creation",
        ("/profile", "/profile-", "/user/", "/users/", "/member/", "/members/", "/author/", "/register", "/signup", "/join"),
        ("create account", "sign up", "register", "member profile", "public profile", "website url", "homepage"),
        3.0,
    ),
)

CMS_FINGERPRINTS: Tuple[Tuple[str, str, float, str], ...] = (
    ("discourse", "Forum Participation", 5.0, "Discourse forum engine detected"),
    ("xenforo", "Forum Participation", 5.0, "XenForo forum software detected"),
    ("phpbb", "Forum Participation", 5.0, "phpBB forum software detected"),
    ("vbulletin", "Forum Participation", 5.0, "vBulletin forum software detected"),
    ("flarum", "Forum Participation", 5.0, "Flarum community forum detected"),
    ("question2answer", "Question Answers (Q&A)", 5.0, "Question2Answer Q&A engine detected"),
    ("phplinkdirectory", "Directory Submission", 5.0, "phpLinkDirectory engine detected"),
    ("phpmydirectory", "Business Listing", 4.5, "phpMyDirectory listing script detected"),
    ("osclass", "Classifieds", 5.0, "Osclass classifieds software detected"),
    ("disqus_thread", "Blog Commenting", 4.5, "Disqus comment thread detected"),
    ("wp-comments-post.php", "Blog Commenting", 5.0, "WordPress native comment form detected"),
)


def _lookup_known_platform(site_boundary: str, target_url: str) -> Optional[Dict[str, Any]]:
    """Return high-confidence platform classification when domain is in KNOWN_PLATFORM_REGISTRY."""
    raw_host = (urlsplit(target_url).hostname or "").lower().strip(".")
    if raw_host.startswith("www.") and len(raw_host) > 4:
        raw_host = raw_host[4:]
    sb = (site_boundary or raw_host or "").lower().strip(".")
    if raw_host in KNOWN_PLATFORM_REGISTRY:
        sb = raw_host
    if sb.startswith("pinterest.") and sb not in KNOWN_PLATFORM_REGISTRY:
        sb = "pinterest.com"
    if sb.startswith("blogspot.") or sb.endswith(".blogspot.com"):
        sb = "blogspot.com"
    if sb.endswith(".wordpress.com") and sb != "wordpress.com":
        sb = "wordpress.com"
    if sb.endswith(".tumblr.com") and sb != "tumblr.com":
        sb = "tumblr.com"
    if sb.endswith(".weebly.com") and sb != "weebly.com":
        sb = "weebly.com"
    if sb.endswith(".wixsite.com") and sb != "wixsite.com":
        sb = "wixsite.com"
    if sb.endswith(".substack.com") and sb != "substack.com":
        sb = "substack.com"
    if sb.endswith(".hashnode.dev"):
        sb = "hashnode.com"

    entry = KNOWN_PLATFORM_REGISTRY.get(sb)
    if not entry:
        return None

    primary_type, secondary_types, link_hint, action_path, reason = entry
    root_base = f"https://{site_boundary}" if site_boundary else target_url
    action_url = urljoin(root_base.rstrip("/") + "/", action_path.lstrip("/")) if action_path else target_url
    if action_path == "/":
        action_url = target_url

    return {
        "primary_type": primary_type,
        "secondary_types": list(secondary_types),
        "confidence": "High",
        "action_url": action_url,
        "link_type_hint": link_hint,
        "evidence": reason,
    }


def _detect_link_attribute_hint(soup: BeautifulSoup, site_boundary: str) -> str:
    """Inspect external outbound links on the page to infer dofollow vs nofollow/ugc policy."""
    ext_total = 0
    nofollow_count = 0
    ugc_count = 0
    dofollow_count = 0

    for a_tag in soup.find_all("a", href=True):
        href = (a_tag.get("href") or "").strip()
        if not href.startswith(("http://", "https://")):
            continue
        host = (urlsplit(href).hostname or "").lower()
        if not host or site_boundary in host:
            continue
        ext_total += 1
        rel_val = a_tag.get("rel") or []
        rel_tokens = {r.lower() for r in (rel_val if isinstance(rel_val, list) else str(rel_val).split())}
        if "ugc" in rel_tokens:
            ugc_count += 1
        elif "nofollow" in rel_tokens or "sponsored" in rel_tokens:
            nofollow_count += 1
        else:
            dofollow_count += 1
        if ext_total >= 40:
            break

    if ext_total == 0:
        return "Unknown"
    if ugc_count > 0 and nofollow_count + ugc_count >= dofollow_count:
        return "Nofollow / UGC"
    if nofollow_count > 0 and dofollow_count == 0:
        return "Nofollow"
    if dofollow_count > 0 and nofollow_count + ugc_count == 0:
        return "Dofollow"
    if dofollow_count > 0 and (nofollow_count + ugc_count) > 0:
        return "Mixed (Dofollow & Nofollow)"
    return "Nofollow"


def classify_html_and_url(
    target_url: str,
    site_boundary: str,
    html_text: str = "",
    status_code: int = 200,
    final_url: str = "",
) -> Dict[str, Any]:
    """
    Deterministic classifier evaluating a target URL and optional HTML document across
    all 18 backlink submission categories. Pure function (safe for offline unit tests).
    """
    eff_url = final_url or target_url
    known = _lookup_known_platform(site_boundary, eff_url)
    if known is not None and not html_text:
        return known

    if status_code in (401, 403, 429, 503) and not html_text:
        return {
            "primary_type": "Protected / Manual Check",
            "secondary_types": [],
            "confidence": "Low",
            "action_url": eff_url,
            "link_type_hint": "Unknown",
            "evidence": f"HTTP {status_code} bot/access gate blocked automated inspection",
        }

    scores: Dict[str, float] = {cat: 0.0 for cat in SUBMISSION_TYPES}
    reasons: Dict[str, List[str]] = {cat: [] for cat in SUBMISSION_TYPES}
    action_candidates: Dict[str, str] = {}

    if known is not None:
        scores[known["primary_type"]] += 8.0
        reasons[known["primary_type"]].append(known["evidence"])
        action_candidates[known["primary_type"]] = known["action_url"]
        for sec in known["secondary_types"]:
            scores[sec] += 3.5

    url_lower = eff_url.lower()
    path_and_query = urlsplit(url_lower).path + ("?" + urlsplit(url_lower).query if urlsplit(url_lower).query else "")

    for cat, path_toks, _body_toks, weight in CATEGORY_URL_AND_NAV_RULES:
        for pt in path_toks:
            if pt in path_and_query:
                scores[cat] += weight
                reasons[cat].append(f"URL path matches '{pt}'")
                action_candidates.setdefault(cat, eff_url)
                break

    link_hint = known["link_type_hint"] if known else "Unknown"
    if html_text:
        soup = None
        try:
            html_lower = html_text[:350_000].lower()

            # Check bot/CAPTCHA gate pages when HTML is tiny and blocked
            if status_code in (403, 429, 503) and any(
                tok in html_lower for tok in ("cf-browser-verification", "attention required", "just a moment", "verify you are human")
            ):
                if known is not None:
                    return known
                return {
                    "primary_type": "Protected / Manual Check",
                    "secondary_types": [],
                    "confidence": "Low",
                    "action_url": eff_url,
                    "link_type_hint": "Unknown",
                    "evidence": f"HTTP {status_code} anti-bot protection page",
                }

            soup = BeautifulSoup(html_text[:350_000], "lxml")

            # CMS / software generator hints
            gen_meta = soup.find("meta", attrs={"name": lambda x: x and x.lower() == "generator"})
            gen_content = ((gen_meta.get("content") or "") if gen_meta else "").lower()
            probe_text = html_lower + " " + gen_content
            for fp_tok, fp_cat, fp_wt, fp_msg in CMS_FINGERPRINTS:
                if fp_tok in probe_text:
                    scores[fp_cat] += fp_wt
                    reasons[fp_cat].append(fp_msg)

            # Inspect page text signals cleanly
            body_text_sample = soup.get_text(" ", strip=True)[:8000].lower()
            for cat, _path_toks, body_toks, weight in CATEGORY_URL_AND_NAV_RULES:
                for bt in body_toks:
                    if bt in body_text_sample or bt in html_lower:
                        scores[cat] += weight * 0.75
                        reasons[cat].append(f"Page signals '{bt}'")
                        break

            # Inspect <a href> navigation & CTAs for direct submission pages
            for a_tag in soup.find_all("a", href=True):
                href = (a_tag.get("href") or "").strip()
                if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                    continue
                abs_href = urljoin(eff_url, href)
                href_host = (urlsplit(abs_href).hostname or "").lower()
                if site_boundary and href_host and site_boundary not in href_host:
                    continue
                link_combo = (abs_href.lower() + " " + a_tag.get_text(" ", strip=True).lower()).strip()
                for cat, path_toks, body_toks, weight in CATEGORY_URL_AND_NAV_RULES:
                    if any(pt in abs_href.lower() for pt in path_toks) or any(bt in link_combo for bt in body_toks):
                        scores[cat] += min(2.5, weight * 0.5)
                        action_candidates.setdefault(cat, abs_href)

            # Inspect <form>, <input>, and <textarea> widgets
            for form in soup.find_all("form"):
                form_action = (form.get("action") or "").lower()
                form_id = (form.get("id") or "").lower()
                form_cls = " ".join(form.get("class") or []).lower() if isinstance(form.get("class"), list) else str(form.get("class") or "").lower()
                form_blob = f"{form_action} {form_id} {form_cls}"

                field_names: List[str] = []
                file_accepts: List[str] = []
                has_comment_ta = False
                has_password = False

                for inp in form.find_all(["input", "textarea", "select"]):
                    itype = (inp.get("type") or "").lower()
                    iname = (inp.get("name") or "").lower()
                    iid = (inp.get("id") or "").lower()
                    iplaceholder = (inp.get("placeholder") or "").lower()
                    field_names.append(f"{iname} {iid} {iplaceholder}")
                    if itype == "password":
                        has_password = True
                    if itype == "file":
                        file_accepts.append((inp.get("accept") or "*").lower())
                    if inp.name == "textarea" and any(k in f"{iname} {iid} {iplaceholder}" for k in ("comment", "reply", "message")):
                        has_comment_ta = True

                all_fields_blob = " ".join(field_names)
                has_url_field = any(k in all_fields_blob for k in ("website", "homepage", "site_url", "your_url", "blog_url", "target_url", "company_url"))

                if "comment" in form_blob or "wp-comments-post" in form_action or (has_comment_ta and has_url_field):
                    scores["Blog Commenting"] += 5.5
                    reasons["Blog Commenting"].append("Comment form" + (" with Website URL field" if has_url_field else ""))
                    action_candidates.setdefault("Blog Commenting", eff_url)

                if any(k in form_blob or k in all_fields_blob for k in ("register", "signup", "sign-up", "create-account", "username")) and (has_password or has_url_field):
                    scores["Profile Creation"] += 4.2
                    reasons["Profile Creation"].append("Account signup / profile form detected")
                    action_candidates.setdefault("Profile Creation", eff_url)

                if has_url_field and any(k in all_fields_blob for k in ("business", "company", "address", "phone", "city", "zip")):
                    scores["Business Listing"] += 4.8
                    reasons["Business Listing"].append("Business NAP + URL submission form")
                    action_candidates.setdefault("Business Listing", eff_url)
                elif has_url_field and any(k in all_fields_blob for k in ("category", "reciprocal", "directory", "title")):
                    scores["Directory Submission"] += 4.5
                    reasons["Directory Submission"].append("URL/category directory submission form")
                    action_candidates.setdefault("Directory Submission", eff_url)

                if any("pdf" in acc or "doc" in acc or "ppt" in acc for acc in file_accepts):
                    scores["PDF / Doc Submission"] += 5.0
                    reasons["PDF / Doc Submission"].append("PDF/document file upload form")
                    action_candidates.setdefault("PDF / Doc Submission", eff_url)
                elif any("video" in acc or "mp4" in acc for acc in file_accepts):
                    scores["Video Submission"] += 5.0
                    reasons["Video Submission"].append("Video file upload form")
                    action_candidates.setdefault("Video Submission", eff_url)
                elif any("image" in acc or "png" in acc or "jpg" in acc for acc in file_accepts):
                    scores["Image Submission"] += 4.2
                    reasons["Image Submission"].append("Image upload form")
                    action_candidates.setdefault("Image Submission", eff_url)

            if link_hint == "Unknown":
                link_hint = _detect_link_attribute_hint(soup, site_boundary)
        finally:
            if soup is not None:
                try:
                    soup.decompose()
                except Exception:
                    pass

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_cat, top_score = ranked[0]

    if top_score < 2.2:
        if status_code >= 400:
            return {
                "primary_type": "Protected / Manual Check",
                "secondary_types": [],
                "confidence": "Low",
                "action_url": eff_url,
                "link_type_hint": link_hint,
                "evidence": f"HTTP {status_code} or protected access",
            }
        return {
            "primary_type": "Editorial / Outreach Only",
            "secondary_types": [],
            "confidence": "Medium",
            "action_url": eff_url,
            "link_type_hint": link_hint,
            "evidence": "Informational/brand site without open signup, comment, or submit forms",
        }

    secondaries = [
        cat for cat, sc in ranked[1:4]
        if sc >= 2.8 and cat != top_cat
    ][:2]

    confidence = "High" if top_score >= 6.0 else ("Medium" if top_score >= 3.5 else "Low")
    ev_list = list(dict.fromkeys(reasons.get(top_cat) or []))[:2]
    evidence_str = "; ".join(ev_list) if ev_list else f"Detected {top_cat} signals on page"

    return {
        "primary_type": top_cat,
        "secondary_types": secondaries,
        "confidence": confidence,
        "action_url": action_candidates.get(top_cat) or eff_url,
        "link_type_hint": link_hint,
        "evidence": evidence_str,
    }


def detect_submission_opportunity(
    raw_url: str,
    fetch_live: bool = True,
    timeout: float = 3.2,
) -> Dict[str, Any]:
    """
    Evaluate a single URL and return its structured backlink submission opportunity profile
    covering all 18 submission categories plus direct submission URL and link attribute hint.
    """
    t0 = time.perf_counter()
    try:
        target_url, _tk, root_url, site_boundary = normalize_user_target(raw_url)
    except Exception as exc:
        return {
            "input_url": raw_url,
            "target_url": raw_url,
            "domain_name": "",
            "status": "FAILED",
            "primary_type": "Protected / Manual Check",
            "secondary_types": [],
            "confidence": "Low",
            "action_url": raw_url,
            "link_type_hint": "Unknown",
            "evidence": str(exc),
            "execution_time_ms": 0.0,
        }

    canon_url = canonicalize_unique_url_key(target_url, site_boundary) or target_url
    known = _lookup_known_platform(site_boundary, canon_url)

    # Layer 1 instant return for unambiguous known platforms (zero wasted HTTP calls)
    if known is not None or not fetch_live:
        res = classify_html_and_url(
            target_url=canon_url,
            site_boundary=site_boundary,
            html_text="",
            status_code=200,
            final_url=canon_url,
        )
        return {
            "input_url": raw_url,
            "target_url": canon_url,
            "domain_name": site_boundary,
            "status": "COMPLETED",
            **res,
            "execution_time_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    # Layer 2/3 lightweight live HTML & internal navigation scan
    html_text = ""
    status_code = 200
    final_url = canon_url
    try:
        validate_url_safety(canon_url)
        client = _get_shared_safe_http_client()
        resp = client.get(canon_url, timeout=timeout)
        status_code = int(resp.status_code)
        final_url = str(resp.url) or canon_url
        ctype = (resp.headers.get("content-type") or "").lower()
        if "html" in ctype or "text" in ctype or not ctype:
            html_text = resp.text or ""

        # If a deep page returned sparse/404 or had minimal content, check root domain once
        if (status_code >= 400 or len(html_text) < 400) and canon_url.rstrip("/") != root_url.rstrip("/"):
            try:
                validate_url_safety(root_url)
                root_resp = client.get(root_url, timeout=timeout)
                if int(root_resp.status_code) == 200 and len(root_resp.text or "") > len(html_text):
                    status_code = 200
                    final_url = str(root_resp.url) or root_url
                    html_text = root_resp.text or ""
            except Exception:
                pass
    except SSRFSecurityViolation as ssrf_err:
        return {
            "input_url": raw_url,
            "target_url": canon_url,
            "domain_name": site_boundary,
            "status": "FAILED",
            "primary_type": "Protected / Manual Check",
            "secondary_types": [],
            "confidence": "Low",
            "action_url": canon_url,
            "link_type_hint": "Unknown",
            "evidence": f"Blocked unsafe target: {ssrf_err}",
            "execution_time_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    except Exception as exc:
        logger.debug(f"Submission probe network note for {canon_url}: {exc}")
        status_code = 503

    res = classify_html_and_url(
        target_url=canon_url,
        site_boundary=site_boundary,
        html_text=html_text,
        status_code=status_code,
        final_url=final_url,
    )
    return {
        "input_url": raw_url,
        "target_url": canon_url,
        "domain_name": site_boundary,
        "status": "COMPLETED",
        **res,
        "execution_time_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
