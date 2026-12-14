"""
LinkPilot AI — 20-Type Backlink Intelligence & Process Discovery Engine.
app/agent/backlink_strategy.py

Inspects live website DOM + URL cues to:
  1. Identify which of the 20 backlink submission types a website supports.
  2. Determine the exact submission process (auth needed, entry route, form type).
  3. Check required Project Kit inputs (e.g., PDF, PPT, URL, Bio, Category) before executing.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

BACKLINK_TYPE_BLUEPRINTS: Dict[str, Dict[str, Any]] = {
    "Profile Submission": {
        "planner_type": "Profile Creation",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("edit profile", "account details", "profile settings", "my profile", "account", "sign up", "register", "log in"),
        "process_steps": "Sign Up / Log In -> Open Profile / Account Settings -> Add Website URL & Bio -> Save & Verify",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "short_bio"),
    },
    "Guest Posting": {
        "planner_type": "Guest Posting",
        "mode": "hybrid",
        "auth_required": False,
        "entry_route_keywords": ("write for us", "contribute", "submit article", "guest post", "become a contributor", "submit post", "contact"),
        "process_steps": "Find Write-for-Us / Contributor Form -> Fill Author & Pitch Details -> Submit or Save Outreach Pitch",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "long_description"),
    },
    "Blog Commenting": {
        "planner_type": "Blog Commenting",
        "mode": "self_serve",
        "auth_required": False,
        "entry_route_keywords": ("leave a comment", "leave a reply", "add comment", "post comment", "reply"),
        "process_steps": "Locate Comment Form -> Fill Name, Email, Website URL & Contextual Comment -> Submit",
        "required_kit_fields": ("brand_name", "contact_email", "project_url"),
    },
    "Forum Submission": {
        "planner_type": "Forum Participation",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("register", "sign up", "log in", "account details", "signature", "new topic", "create thread"),
        "process_steps": "Register / Log In -> Open Profile Signature or Relevant Thread -> Add Website Link -> Save",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "short_bio"),
    },
    "Directory Submission": {
        "planner_type": "Directory Submission",
        "mode": "self_serve",
        "auth_required": False,
        "entry_route_keywords": ("submit site", "submit url", "add url", "add site", "suggest site", "submit link", "add listing"),
        "process_steps": "Open Submit Site / Add URL Form -> Select Category -> Fill Website URL, Title & Description -> Submit",
        "required_kit_fields": ("project_url", "brand_name", "category", "long_description"),
    },
    "Social Bookmarking": {
        "planner_type": "Social Bookmarking",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("submit link", "add bookmark", "submit story", "create post", "sign up", "register", "log in"),
        "process_steps": "Sign Up / Log In -> Click Submit Link / Bookmark -> Fill URL, Title, Tags & Description -> Submit",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "short_bio"),
    },
    "Article Submission": {
        "planner_type": "Article Submission",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("submit article", "publish article", "write article", "new article", "create post", "sign up", "register"),
        "process_steps": "Sign Up / Log In -> Open New Article Editor -> Add Title, Body & Anchor Link -> Publish",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "long_description"),
    },
    "Classified Submission": {
        "planner_type": "Classifieds",
        "mode": "self_serve",
        "auth_required": False,
        "entry_route_keywords": ("post free ad", "post ad", "place ad", "publish ad", "post classified", "register", "log in"),
        "process_steps": "Click Post Free Ad (Login if required) -> Choose Category & City -> Fill Title, Description & URL -> Publish",
        "required_kit_fields": ("project_url", "brand_name", "category", "long_description"),
    },
    "Business Listing": {
        "planner_type": "Business Listing",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("add business", "add listing", "claim listing", "list your business", "free listing", "register", "log in"),
        "process_steps": "Register / Log In -> Open Add Business Form -> Fill Business Name, Website, Category, Phone & Address -> Submit",
        "required_kit_fields": ("brand_name", "project_url", "contact_email", "category"),
    },
    "Image Submission": {
        "planner_type": "Image Submission",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("upload image", "upload", "submit image", "create pin", "sign up", "register"),
        "process_steps": "Sign Up / Log In -> Open Image Upload -> Attach Image + Title, Description & Website URL -> Publish",
        "required_kit_fields": ("contact_email", "project_url", "brand_name"),
    },
    "Infographic Submission": {
        "planner_type": "Infographic Submission",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("submit infographic", "upload infographic", "upload", "sign up", "register"),
        "process_steps": "Sign Up / Log In -> Open Infographic Submit Form -> Attach File + Source URL & Description -> Submit",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "long_description"),
    },
    "PDF Submission": {
        "planner_type": "PDF / Doc Submission",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("upload document", "upload pdf", "upload", "submit pdf", "publish", "sign up", "register", "log in"),
        "process_steps": "Sign Up / Log In -> Open Upload Form -> Attach PDF File + Title, Description & Website -> Publish",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "pdf_file_path"),
    },
    "Document Sharing": {
        "planner_type": "PDF / Doc Submission",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("upload presentation", "upload document", "upload", "share slides", "sign up", "register", "log in"),
        "process_steps": "Sign Up / Log In -> Open Upload Form -> Attach PPT/PPTX/DOC File + Title, Tags & Website -> Publish",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "ppt_file_path"),
    },
    "Web 2.0 Submission": {
        "planner_type": "Web 2.0 Blogs",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("new story", "write", "create post", "new post", "create your blog", "start a blog", "sign up", "register"),
        "process_steps": "Sign Up / Log In -> Create Blog / New Post -> Insert Content & Project Website Link -> Publish",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "long_description"),
    },
    "Q&A Submission": {
        "planner_type": "Question Answers (Q&A)",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("answer", "reply", "ask question", "sign up", "register", "log in"),
        "process_steps": "Sign Up / Log In -> Find Relevant Question -> Write Helpful Answer with Reference Link -> Post",
        "required_kit_fields": ("contact_email", "project_url", "brand_name"),
    },
    "Press Release Submission": {
        "planner_type": "Digital PR / HARO",
        "mode": "self_serve",
        "auth_required": True,
        "entry_route_keywords": ("submit press release", "publish release", "press release", "register", "sign up", "log in"),
        "process_steps": "Sign Up / Log In -> Open Submit Press Release -> Fill Headline, Pitch & Company URL -> Submit",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "long_description"),
    },
    "Podcast Backlinks": {
        "planner_type": "Editorial / Outreach Only",
        "mode": "outreach",
        "auth_required": False,
        "entry_route_keywords": ("be a guest", "podcast", "contact", "pitch", "submit"),
        "process_steps": "Detect Podcast Guest / Contact Page -> Prepare Guest Pitch with Brand & Website URL -> Outreach",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "long_description"),
    },
    "Resource Page Link Building": {
        "planner_type": "Editorial / Outreach Only",
        "mode": "outreach",
        "auth_required": False,
        "entry_route_keywords": ("suggest resource", "submit resource", "contact", "suggest link"),
        "process_steps": "Detect Resource Page & Contact Route -> Suggest Relevant Website Resource via Contact / Outreach",
        "required_kit_fields": ("contact_email", "project_url", "brand_name", "short_bio"),
    },
    "Broken Link Building": {
        "planner_type": "Editorial / Outreach Only",
        "mode": "outreach",
        "auth_required": False,
        "entry_route_keywords": ("contact", "report broken", "feedback"),
        "process_steps": "Identify Outbound Resource Page -> Prepare Replacement Link Outreach Pitch -> Contact Site Owner",
        "required_kit_fields": ("contact_email", "project_url", "brand_name"),
    },
    "Link Reclamation": {
        "planner_type": "Editorial / Outreach Only",
        "mode": "outreach",
        "auth_required": False,
        "entry_route_keywords": ("contact", "editorial", "corrections"),
        "process_steps": "Identify Brand Mention / Contact Page -> Request Backlink Attribution to Project URL -> Outreach",
        "required_kit_fields": ("contact_email", "project_url", "brand_name"),
    },
}

_INITIAL_TO_CANONICAL: Dict[str, str] = {
    "Profile Creation": "Profile Submission",
    "Classifieds": "Classified Submission",
    "Question Answers (Q&A)": "Q&A Submission",
    "Forum Participation": "Forum Submission",
    "Web 2.0 Blogs": "Web 2.0 Submission",
    "Digital PR / HARO": "Press Release Submission",
    "PDF / Doc Submission": "PDF Submission",
}


def discover_live_backlink_type(
    dom_snapshot: Dict[str, Any],
    page_url: str = "",
    initial_type: str = "",
) -> Dict[str, Any]:
    """
    Inspect live DOM controls, links, headings, and URL to classify which of the 20
    backlink types the current page supports, along with confidence and evidence.
    """
    url_low = (page_url or "").lower()
    title_low = str(dom_snapshot.get("page_title") or "").lower()
    h1_low = str(dom_snapshot.get("h1") or "").lower()
    vis_low = str(dom_snapshot.get("visible_text_sample") or "").lower()[:2000]
    fields = dom_snapshot.get("fields") or []
    buttons = dom_snapshot.get("buttons") or []
    links = dom_snapshot.get("links") or []

    cta_blob = " ".join(
        f"{el.get('text', '')} {el.get('href', '')}".lower()
        for el in (buttons + links)
    )
    field_blob = " ".join(
        f"{f.get('type', '')} {f.get('name', '')} {f.get('label', '')} {f.get('placeholder', '')} {f.get('accept', '')}".lower()
        for f in fields
    )
    combo = f"{url_low} {title_low} {h1_low} {cta_blob[:2500]} {field_blob[:1500]}"

    scores: Dict[str, Tuple[float, List[str]]] = {}

    def _bump(btype: str, pts: float, ev: str) -> None:
        cur_s, cur_ev = scores.get(btype, (0.0, []))
        cur_ev.append(ev)
        scores[btype] = (cur_s + pts, cur_ev)

    # 1. File / Document / PPT / PDF / Image / Infographic cues
    if ".ppt" in field_blob or any(k in combo for k in ("upload presentation", "powerpoint", "slideshare", "slideserve", "share slides", ".pptx")):
        _bump("Document Sharing", 0.85, "ppt_or_presentation_upload_cues")
    if ".pdf" in field_blob or any(k in combo for k in ("upload pdf", "submit pdf", "upload document", "flipbook", "scribd", "calameo", "issuu")):
        _bump("PDF Submission", 0.85, "pdf_upload_cues")
    if any(k in combo for k in ("submit infographic", "upload infographic", "infographic")):
        _bump("Infographic Submission", 0.78, "infographic_cues")
    if any(k in combo for k in ("upload image", "upload photo", "image hosting")):
        _bump("Image Submission", 0.75, "image_upload_cues")

    # 2. Classifieds & Business Listing & Directory
    if any(k in combo for k in ("post free ad", "post an ad", "post ad", "classified", "freeclassified")):
        _bump("Classified Submission", 0.88, "classified_ad_cues")
    if any(k in combo for k in ("add business", "claim listing", "list your business", "business directory", "local business")):
        _bump("Business Listing", 0.84, "business_listing_cues")
    if any(k in combo for k in ("submit site", "submit url", "add url", "add site", "suggest site", "submit link")):
        _bump("Directory Submission", 0.84, "directory_submit_cues")

    # 3. Blog Commenting
    if any(k in field_blob for k in ("comment", "reply")) and any(k in field_blob for k in ("website", "url", "email")):
        _bump("Blog Commenting", 0.90, "comment_form_with_website_field")
    elif any(k in combo for k in ("leave a comment", "leave a reply", "post comment")):
        _bump("Blog Commenting", 0.78, "comment_cta_visible")

    # 4. Web 2.0 / Article / Guest Posting / Press Release / Q&A / Forum / Bookmarking
    if any(k in combo for k in ("write a story", "new story", "create your blog", "start a blog", "medium.com", "substack", "tumblr")):
        _bump("Web 2.0 Submission", 0.82, "web2_publishing_cues")
    if any(k in combo for k in ("submit press release", "press release", "pr distribution")):
        _bump("Press Release Submission", 0.84, "press_release_cues")
    if any(k in combo for k in ("write for us", "guest post", "become a contributor", "guest author")):
        _bump("Guest Posting", 0.80, "guest_post_cues")
    if any(k in combo for k in ("submit article", "publish article", "article directory")):
        _bump("Article Submission", 0.80, "article_submission_cues")
    if any(k in combo for k in ("ask question", "ask a question", "answer question", "q&a")):
        _bump("Q&A Submission", 0.78, "qa_cues")
    if any(k in combo for k in ("forum", "xenforo", "phpbb", "threads/", "create thread", "ucp.php")):
        _bump("Forum Submission", 0.82, "forum_platform_cues")
    if any(k in combo for k in ("bookmark", "add bookmark", "social bookmarking")):
        _bump("Social Bookmarking", 0.80, "social_bookmarking_cues")

    # 5. Outreach-only types
    if any(k in combo for k in ("be a guest", "podcast guest", "listen on apple podcasts", "spotify podcast")):
        _bump("Podcast Backlinks", 0.76, "podcast_cues")
    if any(k in combo for k in ("useful resources", "helpful resources", "resource page", "suggest a resource", "suggest a link")):
        _bump("Resource Page Link Building", 0.74, "resource_page_cues")

    # 6. Profile Submission fallback when registration/login/profile controls exist
    has_auth_or_profile = any(
        k in combo
        for k in ("sign up", "register", "create account", "join free", "log in", "login", "edit profile", "account details", "profile")
    )
    if has_auth_or_profile:
        _bump("Profile Submission", 0.62, "auth_or_profile_controls_visible")

    # Seed from initial_type if specific
    mapped_init = _INITIAL_TO_CANONICAL.get(initial_type, initial_type)
    if mapped_init in BACKLINK_TYPE_BLUEPRINTS:
        _bump(mapped_init, 0.35, f"classifier_seed:{initial_type}")

    if scores:
        best_type, (best_score, best_ev) = max(scores.items(), key=lambda kv: kv[1][0])
    else:
        best_type = "Profile Submission"
        best_score = 0.45
        best_ev = ["default_profile_fallback"]

    bp = BACKLINK_TYPE_BLUEPRINTS[best_type]
    return {
        "backlink_type": best_type,
        "planner_type": bp["planner_type"],
        "mode": bp["mode"],
        "confidence": round(min(0.99, best_score), 2),
        "evidence": best_ev[:5],
        "blueprint": bp,
    }


def analyze_backlink_requirements(
    backlink_type: str,
    project_kit: Dict[str, Any],
) -> Dict[str, Any]:
    """Check whether Project Kit has all required inputs/files for the detected backlink type."""
    bp = BACKLINK_TYPE_BLUEPRINTS.get(backlink_type) or BACKLINK_TYPE_BLUEPRINTS["Profile Submission"]
    missing: List[str] = []
    for req in bp.get("required_kit_fields", ()):
        val = str(project_kit.get(req) or "").strip()
        if req in ("pdf_file_path", "ppt_file_path"):
            if not val or not os.path.exists(val):
                missing.append(req)
        elif not val:
            missing.append(req)

    return {
        "ready": len(missing) == 0,
        "missing_requirements": missing,
        "process_summary": bp["process_steps"],
        "entry_route_keywords": bp["entry_route_keywords"],
        "auth_required": bool(bp["auth_required"]),
    }


def generate_outreach_summary(
    backlink_type: str,
    page_url: str,
    dom_snapshot: Dict[str, Any],
    project_kit: Dict[str, Any],
) -> str:
    """Generate a concise outreach pitch note for editorial / outreach-only backlink types."""
    brand = str(project_kit.get("brand_name") or "Our Brand").strip()
    proj_url = str(project_kit.get("project_url") or "").strip()
    title = str(dom_snapshot.get("page_title") or page_url).strip()[:80]
    desc = str(project_kit.get("short_bio") or project_kit.get("long_description") or "").strip()[:160]
    return (
        f"[{backlink_type} Outreach Ready] Target: {title} ({page_url}) | "
        f"Pitch {brand} ({proj_url}): {desc}"
    )
