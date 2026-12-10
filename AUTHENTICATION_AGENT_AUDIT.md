# AUTHENTICATION AGENT AUDIT (`Phase 1`)

**Date:** 2026-12-09  
**Scope:** Read-only architecture, workflow, security, and test audit of `app/agent/` and its CLI, Web API, and security integrations.  
**Status:** Audit complete. No source code, database, or configuration files were modified.

---

## 1. Current Architecture

The authentication and backlink automation agent is organized as a local Playwright-driven browser runner synced with a RAM + MongoDB campaign queue over REST APIs:

| Module | Actual Responsibility | Key Dependencies |
| :--- | :--- | :--- |
| [project_kit.py](file:///Volumes/HIKVISION/seo-automation/app/agent/project_kit.py) | Crawls target project URL (SSRF-guarded) to extract brand name, bio, description, category, keywords, NAP, logo URL, and generates a random 14-char `signup_password`. | `BeautifulSoup`, `ssrf_guard`, `ondemand`, `mongo_store` |
| [campaign_store.py](file:///Volumes/HIKVISION/seo-automation/app/agent/campaign_store.py) | Dual RAM (`OrderedDict`, max 100) + MongoDB (`agent_campaigns`, `agent_tasks`) queue. Classifies URLs via `submission_classifier`, claims `PENDING` tasks atomically, updates status/logs, and masks `signup_password` when `include_secrets=False`. | `submission_classifier`, `mongo_store`, `ondemand` |
| [dom_planner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/dom_planner.py) | Deterministic DOM classifier & action planner (`LOGIN`, `SIGNUP`, `AUTH_EMAIL_STEP`, `LOGGED_IN`, `SUBMISSION_FORM`, `LANDING`) with human-gate detection (CAPTCHA/Turnstile/hCaptcha/Altcha/OTP/SSO), form-scoped field mapping, and Gemini 2.5 Flash CTA fallback. | `httpx`, `os.environ["GEMINI_API_KEY"]` |
| [runner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/runner.py) | Visible/headless Chrome runner via Playwright `launch_persistent_context`. Injects `DOM_EXTRACTION_JS`, `COOKIE_DISMISS_JS`, and floating HUD (`#lp-agent-hud`), executes 16-step per-site loop, handles pause/resume gates, probes auth/post-auth URLs, and syncs via `AgentApiClient`. | `playwright.sync_api`, `dom_planner`, `site_playbooks`, `email_verifier`, `httpx`, `rich` |
| [site_playbooks.py](file:///Volumes/HIKVISION/seo-automation/app/agent/site_playbooks.py) | JSON file store (`./data/agent_site_playbooks.json`) persisting per-domain `platform_family`, `auth_url`, `profile_or_submit_url`, `last_status`, `success_count`, and verified `(email -> password)` pairs. | `json`, `os`, `threading` |
| [email_verifier.py](file:///Volumes/HIKVISION/seo-automation/app/agent/email_verifier.py) | Pure-stdlib `imaplib` + `email` bridge polling `INBOX` (last 25 messages within `lookback_seconds=420`) to extract 4–8 digit OTPs or activation URLs matching `target_domain`. | `imaplib`, `email`, `os.environ` (`LP_IMAP_*`) |
| [cli.py](file:///Volumes/HIKVISION/seo-automation/app/commands/cli.py#L940-L1042) | Exposes `./dataengine agent run`, `test-auth`, `save-cred`, and `status`. | `typer`, `runner`, `site_playbooks` |
| [server.py](file:///Volumes/HIKVISION/seo-automation/app/web/server.py#L7442-L7719) | Exposes `/api/agent/autofill-project`, `/api/agent/campaigns`, `/api/agent/campaigns/{id}`, `/api/agent/next-task`, `/api/agent/update-task`, `/api/agent/reset-tasks`. | `campaign_store`, `project_kit` |
| [crypto.py](file:///Volumes/HIKVISION/seo-automation/app/security/crypto.py) | AES-256-GCM + HKDF-SHA256 (`LINKPILOT_MASTER_KEY`). **Currently unused by `app/agent/`**. | `cryptography`, `settings` |

### Playwright Browser Configuration ([runner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/runner.py#L1631-L1658))
- Uses `pw.chromium.launch_persistent_context` with `user_data_dir="./data/agent_browser_profile"`, viewport `1320x860`, `ignore_default_args=["--enable-automation"]` (plus `--no-sandbox` on `darwin`/`win32`), and `args=["--disable-blink-features=AutomationControlled"]`.
- Prefers system Chrome/Brave binaries when found, falling back to Playwright's bundled Chromium.
- **Anti-bot risk:** `--disable-blink-features=AutomationControlled` + persistent Google session cookies (`_has_google_session_cookies`) are used to attempt 1-click Google OAuth across third-party sites without checking whether the target platform permits automation.

---

## 2. Existing Workflow Diagrams

### Login & Signup Execution Loop (`_execute_single_task_playwright`)
```mermaid
flowchart TD
    A["Claim Task + Load Playbook"] --> B{"Read-only viewer URL?"}
    B -- Yes --> S1["SKIPPED"]
    B -- No --> C["Navigate to action_url / learned auth_url"]
    C -- Timeout --> F1["FAILED"]
    C -- OK --> D["Step Loop 1..16: Dismiss Cookies + SPA Hydration"]
    D --> E{"Email verification sent screen?"}
    E -- Yes --> E1["_wait_for_mail_verification (IMAP / New Tab / HUD)"]
    E -- No --> G{"detect_human_verification_gate"}
    G -- "CAPTCHA + fillable form" --> H["Defer gate until form filled"]
    G -- "Other gate (SSO/OTP/CAPTCHA)" --> G1["_wait_or_prompt_on_gate -> NEEDS_USER_ACTION"]
    H --> I["is_logged_in_screen?"]
    G -- Clear --> I
    I -- Yes --> I1["Save Playbook + Check Live Backlink"]
    I -- No --> J["plan_form_actions"]
    J --> K{"mode"}
    K -- "NEEDS_USER_FILE" --> N1["NEEDS_USER_ACTION"]
    K -- "CLICK_ELEMENT / CLICK_LINK" --> C1["Click CTA / Navigate -> Next Step"]
    K -- "FILL_AND_SUBMIT" --> L["Fill Fields + Cascading Selects + Submit"]
    L --> M{"Signup<->Login Error Markers?"}
    M -- "Already exists / Not found" --> M1["pending_auth_switch (1x) -> Continue"]
    M -- "Stuck / Rejected" --> N2["NEEDS_USER_ACTION"]
    K -- "NO_ACTION" --> P{"authenticated_ok?"}
    P -- Yes --> P1["_probe_post_auth_dashboard_url"]
    P -- No --> P2["_probe_direct_auth_url"]
```

---

## 3. Login Failure Analysis

Tracing the 10-step login lifecycle across `runner.py` and `dom_planner.py`:

1. **Website navigation (`_navigate_resilient`):** Uses `wait_until="domcontentloaded"` (18s) + 1200ms sleep. Does not detect HTTP `429 Too Many Requests`, `403 Forbidden`, or `Retry-After` headers; treats 404/410/500/502 as the only retryable statuses before returning `True` even on 403 block pages.
2. **Login page detection (`classify_auth_screen` + `_probe_direct_auth_url`):**
   - `LOGGED_IN` check runs **before** `LOGIN`/`SIGNUP` (`if not pwd_fields and any(tok in nav_blob for tok in LOGGED_IN_NAV_MARKERS)`). Pages with a "My Account" or "Settings" link in the header and a JS-lazy-loaded password modal can be misclassified as `LOGGED_IN`.
   - `_probe_direct_auth_url` uses `context.request.get()` (raw HTTP without JS execution) and only probes `AUTH_PROBE_PATHS` once per origin. If a site uses `/auth`, `/users/login`, `/account/signin`, or hash routes (`#/auth`), probing misses it.
3. **Authentication method detection:**
   - When `prefer_google_oauth=True` (auto-enabled whenever Google session cookies exist in Chrome), `plan_form_actions` **unconditionally** prioritizes `Continue with Google` over Email/Password if `not already_registered`. If the user has not authorized that third-party site or the site rejects OAuth, it still clicks it first.
   - `EMAIL_EXPAND_CTAS` only triggers when `not has_primary_text_input`. If a page has a visible search box or newsletter input that slips past the regex filter, `has_primary_text_input` is `True` and `EMAIL_EXPAND_CTAS` is skipped.
4. **Email/username field identification:**
   - Combined `email or username` fields check exact substrings (`email or username`, `username or email`, `login_id`, `identifier`, `user_login`). Non-standard labels like `"Account"`, `"Handle or Email"`, or `"Member ID"` fall through to `brand_name` (line 1206) or get skipped in `LOGIN` mode (line 1130).
5. **Password field identification & fallback:**
   - **Critical bug in `dom_planner.py:974`:** If `signup_password` is missing or masked (`"********"`), `plan_form_actions` silently substitutes a hardcoded fallback `"Rw#94kLm28@xPq"`. During `LOGIN`, this causes guaranteed wrong-password failures and potential account lockouts.
6. **Form submission:**
   - `_pick_form_submit_button` falls back to `buttons` outside `target_form_idx` if no scoped button matches, risking clicking a navbar search/CTA button.
   - `page.locator(sub_sel).first.click(timeout=5500)` does not wait for network/navigation idle beyond a fixed `2800ms` sleep.
7. **Error detection:**
   - `DOM_EXTRACTION_JS` only inspects `[role="alert"], .error, .error-message, .invalid-feedback, .field-error, [data-test-id*="error"]`. Toast notifications, `.alert-danger`, `.text-red-500`, or inline `<p>` errors are missed unless captured in `visible_text_sample[:1200]`.
   - `LOGIN_TO_SIGNUP_ERROR_MARKERS` includes `"invalid email or password"` and `"incorrect email or password"`. On wrong-password login, the agent **auto-switches to Signup** (`TO_SIGNUP`) instead of recognizing a credential mismatch!
8. **Successful login verification:**
   - `is_logged_in_screen` relies solely on absence of `pwd_fields` + presence of `LOGGED_IN_NAV_MARKERS` anywhere in buttons/links. Many marketing sites have `"My Account"` or `"Settings"` in the footer/header even when logged out, causing false-positive `authenticated_ok = True` and saving unverified credentials to `site_playbooks.py`.
9. **Session handling:**
   - Relies on a single shared Chrome `user_data_dir` (`./data/agent_browser_profile`). No per-campaign or per-account session isolation, no explicit session expiry check, and no revocation/disconnect mechanism.
10. **Recovery from failures:**
    - `submitted_form_attempts` stops after `prev_tries >= 1` if no switch marker matches, immediately marking `NEEDS_USER_ACTION` with no distinction between transient network/timeout errors, rate limits, and invalid credentials.

---

## 4. Signup Failure Analysis

Tracing the 12-step signup lifecycle:

1. **Registration page detection:** Same `_probe_direct_auth_url` limitations as Login; also, `classify_auth_screen` treats a single-password form without explicit `"log in"`/`"forgot"` text as `SIGNUP` (line 514), which can misclassify minimalist login pages.
2. **Signup form identification:** `active_form_idx` scoring works well for dual forms, but if fields are rendered outside `<form>` tags (`form_idx is None`), `active_form_idx` is `None` and all page inputs (including unrelated widgets) are processed.
3. **Dynamic field detection:** `DOM_EXTRACTION_JS` snapshots once after `_wait_for_spa_hydration`. Multi-field progressive reveals (e.g., password strength meter unlocking confirm-password, or radio-button reveals) are not re-snapshotted mid-fill (only `<select>` elements are re-polled in `runner.py:1370-1397`).
4. **Required vs optional field identification:**
   - `dom_planner.py` fills **every** recognized field on a signup form—including optional DOB, age, phone, address, city, and bio—using hardcoded synthetic defaults (`1995-05-15`, `age=29`, `address="Main Street"`, `country="India"`). This violates data-minimization and fails validation on sites with different country/format rules.
   - Radio buttons (`type="radio"`), custom dropdowns (`[role="combobox"]`, `div.select`), and multi-selects are **completely ignored** by `DOM_EXTRACTION_JS` and `plan_form_actions`.
5. **Multi-step signup handling:**
   - `AUTH_EMAIL_STEP` handles email-first wizards, but if step 2 asks for OTP before password, or asks for workspace/organization name + role selection (custom cards/radios), `plan_form_actions` returns `NO_ACTION` and exits the loop.
6. **Form filling:**
   - `_fill_field_atomic` uses `loc.fill()` + synthetic `input`/`change`/`blur` events, which works for most React/Vue inputs, but fails on masked phone/date inputs or custom shadow-DOM components.
7. **User review before final submission:**
   - `confirm_before_submit` only works when `sys.stdin.isatty()` is true (terminal prompt `input()`). In Web UI / non-TTY runs, **there is no pre-submit review UI** in the Chrome HUD (`#lp-agent-hud`).
8. **Form submission:** Same `2800ms` fixed wait + `same_form_still_stuck` heuristic. If a signup succeeds via an AJAX toast without URL change and without matching `SUBMISSION_SUCCESS_PHRASES`, `same_form_still_stuck` is `True` and the agent falsely reports failure.
9. **Email verification:**
   - `runner.py:1081` only enters `_wait_for_mail_verification` when `not (snapshot.get("fields") or [])`. Many sites keep a "Resend email" or "Change email" input visible on the verification screen, causing `fields` to be non-empty and **skipping email verification wait entirely**.
   - `email_verifier.py` searches the last 25 `INBOX` messages only (misses Spam/Promotions folders) and matches `dom_root` in `sender/subject/body`, which can match third-party marketing emails if `dom_root` is a common word.
10. **OTP/MFA/CAPTCHA handling:**
    - `CAPTCHA` detection is solid for visible widgets, but `defer_inline_captcha_until_filled` retries up to 2 times (`captcha_gate_hits > 2`) and resets `submitted_form_attempts.clear()` on first clearance.
    - Passkeys / WebAuthn prompts and SMS-only OTPs are not explicitly distinguished from email OTPs.
11. **Account creation verification:**
    - `record_site_playbook` is called as soon as `is_logged_in_screen` returns `True`, which can trigger prematurely before account activation/profile completion.
12. **Failure recovery:**
    - Username-taken retry (`username_attempt += 1`) only triggers if `last_validation_err` matches `("taken", "already in use", "unavailable", "username")` **on the second attempt** (`prev_tries == 1`), after `submitted_form_attempts` already incremented; if `last_validation_err` was empty (error only in `vis_low`), username retry never triggers.

---

## 5. Security Vulnerabilities

| Severity | Finding | Location | Risk |
| :--- | :--- | :--- | :--- |
| **Critical** | **Plaintext password persistence in local JSON** | [site_playbooks.py](file:///Volumes/HIKVISION/seo-automation/app/agent/site_playbooks.py#L123-L126) | Verified passwords are written in plaintext to `./data/agent_site_playbooks.json` (`credentials[email] = password`), bypassing `app/security/crypto.py`. |
| **Critical** | **Plaintext password persistence in RAM & MongoDB** | [campaign_store.py](file:///Volumes/HIKVISION/seo-automation/app/agent/campaign_store.py#L122-L145) | `create_agent_campaign` stores `project_kit` (including `signup_password`) in plaintext in MongoDB `agent_campaigns` and returns it unmasked in `claim_next_agent_task` (`include_secrets` not applied). |
| **High** | **No authentication on `/api/agent/*` endpoints** | [server.py](file:///Volumes/HIKVISION/seo-automation/app/web/server.py#L7442-L7719) | Any client reaching the server can call `POST /api/agent/next-task` and receive `project_kit` containing `signup_password` in plaintext, or mutate task states. |
| **High** | **Hardcoded fallback password in planner** | [dom_planner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/dom_planner.py#L974) | Hardcoded string literal `"Rw#94kLm28@xPq"` used whenever `signup_password` is missing or masked (`"********"`). |
| **High** | **Default insecure `LINKPILOT_MASTER_KEY`** | [settings.py](file:///Volumes/HIKVISION/seo-automation/app/config/settings.py#L19-L22) | Default key `"mock-master-key-must-be-changed-in-prod-32bytes!"` is shipped in source; if `crypto.py` is enabled without env override, encryption uses a known key. |
| **Medium** | **CLI password & IMAP password exposure** | [cli.py](file:///Volumes/HIKVISION/seo-automation/app/commands/cli.py#L944-L996) | `--password` and `--imap-password` are passed as CLI flags (visible in shell history and process `ps` listings). |
| **Medium** | **OTP logged to stdout** | [runner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/runner.py#L720), [runner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/runner.py#L898) | Auto-extracted OTP codes are printed directly to console output (`Auto-filled OTP ...`). |
| **Medium** | **Shared persistent browser profile & Google session reuse** | [runner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/runner.py#L822-L828), [runner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/runner.py#L1646-L1658) | Single `./data/agent_browser_profile` holds all cookies/sessions across all sites and auto-enables Google OAuth across arbitrary third-party sites without per-site consent tracking. |

---

## 6. Test Results

Executed `.venv/bin/python3 -m pytest -q --tb=short` (read-only, sandboxed, no live website signups):

- **Total Tests:** 237
- **Passed:** 224
- **Failed:** 13
- **Skipped:** 0

### Failure Breakdown
1. **11 Live-Network Failures (Sandbox DNS Blocked):**
   - `tests/test_bing_m4.py::test_m4_bing_service_availability_probe`
   - `tests/test_commoncrawl_m1a.py` (3 tests)
   - `tests/test_commoncrawl_m1b.py` (2 tests)
   - `tests/test_rdap_m2.py` (2 tests)
   - `tests/test_wayback_m3.py` (3 tests)
   - All 11 fail on external DNS resolution (`[Errno 8] nodename nor servname provided, or not known`) inside the offline sandbox.
2. **2 Database Lineage Hash Regressions:**
   - `tests/test_cli_isolation.py::test_cli_physical_db_path_invariance`
   - `tests/test_ondemand_and_web.py::test_cli_authority_check_and_db_invariance`
   - Both fail because `./data/linkpilot.db` SHA-256 differs from the recorded `post_m5_baseline` hash (`469910fd...`).
3. **Agent-Specific Tests (6/6 Passed):**
   - `test_backlink_agent_campaign_queue_and_dom_planner`
   - `test_agent_auth_hardening_and_manual_gate_resume`
   - `test_agent_playbooks_imap_and_phase2_platform_routing`
   - `test_agent_log_fixes_classification_traps_city_and_reset_all`
   - `test_agent_mail_wait_new_tabs_and_google_oauth_hybrid`
   - `test_agent_auth_benchmark_patterns_from_live_logs`

### Missing Test Coverage
- **Zero end-to-end Playwright tests** (even against local mock HTML/HTTP fixtures) covering `_execute_single_task_playwright`, `_fill_field_atomic`, `_wait_or_prompt_on_gate`, or `_wait_for_mail_verification`.
- **Zero tests** for `AgentApiClient` and `/api/agent/*` auth/secret-masking behavior.
- **Zero security tests** for secret redaction in logs/console, encrypted playbook storage, or rejecting hardcoded fallback passwords.
- **Zero tests** for `UNSUPPORTED` site policy enforcement, HTTP `429` / `RATE_LIMITED` handling, or `PUBLISHED_NOFOLLOW` vs `PENDING_REVIEW` outcome accuracy.

---

## 7. Four-Layer Architecture Gap Analysis

### Layer A: Website Intelligence
- **Exists:** 18-category `KNOWN_PLATFORM_REGISTRY` in `submission_classifier.py`; `detect_platform_family` in `dom_planner.py`; `detect_human_verification_gate`.
- **Partial:** `submission_classifier.py` classifies *what* a site is, but not *whether automation is permitted* (`allowed_method`, `policy_url`, `automation_status`).
- **Missing:** Terms/robots/API-availability gate returning `UNSUPPORTED` before browser launch; HTTP `429` / `Retry-After` rate-limit detection; accurate distinction between `nofollow`/`ugc`/`pending` outcomes.
- **Incorrect:** Assumes all non-read-only sites are automatable in Chrome; auto-enables Google OAuth across unrelated sites based solely on Chrome cookie presence.
- **Files:** `app/authority/submission_classifier.py`, `app/agent/dom_planner.py`, `app/agent/runner.py`.

### Layer B: Deterministic State Machine
- **Exists:** `VALID_TASK_STATUSES` in `campaign_store.py` (`PENDING`, `RUNNING`, `NEEDS_USER_ACTION`, `SUBMITTED`, `LIVE_VERIFIED`, `SKIPPED`, `FAILED`); `classify_auth_screen` in `dom_planner.py`; Signup↔Login switch markers.
- **Partial:** Pause/resume exists via `_wait_or_prompt_on_gate` and `_wait_for_mail_verification`, but skips mail-wait if any `<input>` remains on the verification page.
- **Missing:** Explicit `UNSUPPORTED`, `RATE_LIMITED`, `PENDING_REVIEW`, `PUBLISHED_NOFOLLOW`, `REJECTED`, `REMOVED` states; per-run audit state transitions (`READY → NEEDS_USER → READY → SUBMITTED → PENDING_REVIEW → ...`); pre-submit user review gate in HUD/UI.
- **Incorrect:** `"invalid email or password"` triggers `LOGIN_TO_SIGNUP` switch; `is_logged_in_screen` false-positives on header/footer links; hardcoded fallback password in `dom_planner.py`.
- **Files:** `app/agent/campaign_store.py`, `app/agent/dom_planner.py`, `app/agent/runner.py`.

### Layer C: AI Planner and Site Playbook Memory
- **Exists:** `site_playbooks.py` (learns `auth_url`, `profile_or_submit_url`, `platform_family`, `success_count`); Gemini 2.5 Flash CTA fallback and contextual reply generator in `dom_planner.py`.
- **Partial:** Playbook records `last_status` and `auth_url`, but not `allowed_method`, `automation_status`, `requires_human_gate`, or `link_attribute`.
- **Missing:** Encrypted secret references (`vault_secret_ref`) using `crypto.py`; explicit user-authorization & consent records per domain; support for radio buttons and `[role="combobox"]` in `DOM_EXTRACTION_JS`.
- **Incorrect:** Plaintext password storage in `agent_site_playbooks.json` and `agent_campaigns`; LLM CTA fallback prompt only runs when `NO_ACTION`, with no structured schema validation of returned selectors.
- **Files:** `app/agent/site_playbooks.py`, `app/agent/dom_planner.py`, `app/agent/project_kit.py`.

### Layer D: Automated QA and Verification
- **Exists:** 6 solid unit tests in `tests/test_ondemand_and_web.py` testing `dom_planner` snapshots, `site_playbooks`, `email_verifier`, and `campaign_store` state helpers.
- **Partial:** `_verify_live_backlink_in_html` checks domain substring in HTML, without checking `rel="nofollow"`/`ugc` or anchor visibility.
- **Missing:** Local mock-server Playwright integration tests; secret-redaction/log-hygiene tests; rate-limit & `UNSUPPORTED` policy tests; API auth/masking tests.
- **Incorrect:** `LIVE_VERIFIED` marks success on simple substring match (`//domain` or `.domain` anywhere in raw HTML, including hidden/meta/script tags).
- **Files:** `tests/test_ondemand_and_web.py` (new test file recommended in Phase 2), `app/agent/runner.py`.

---

## 8. Prioritized Implementation Roadmap

1. **P0 — Security & Credential Hygiene (Must Fix First):**
   - Encrypt credentials in `site_playbooks.py` and `campaign_store.py` using `app/security/crypto.py` (or store only `vault_secret_ref`), remove `"Rw#94kLm28@xPq"` fallback in `dom_planner.py`, stop printing OTPs to console, and add bearer/API-key auth on `/api/agent/*`.
2. **P0 — Fix Critical Login/Signup Logic Bugs:**
   - Remove `"invalid email or password"` / `"incorrect email or password"` from `LOGIN_TO_SIGNUP_ERROR_MARKERS`.
   - Fix `is_logged_in_screen` to avoid false positives on unauthenticated nav/footer links (require auth-session evidence or absence of login/signup CTAs in main content).
   - Fix email-verification screen detection so a "Resend email" input doesn't bypass `_wait_for_mail_verification`.
3. **P1 — Deterministic State Machine & Policy Compliance:**
   - Add `UNSUPPORTED`, `RATE_LIMITED`, `PENDING_REVIEW`, `PUBLISHED_NOFOLLOW`, `REJECTED`, `REMOVED` states and HTTP `429` / `Retry-After` handling.
   - Require explicit per-site policy clearance (`allowed_method`) before launching browser automation, and require explicit user opt-in for Google OAuth per site.
   - Add non-TTY Chrome HUD pre-submit review when `confirm_before_submit=True`.
4. **P1 — Form & DOM Reliability:**
   - Support `type="radio"` and `[role="combobox"]` in `DOM_EXTRACTION_JS` + `dom_planner.py`.
   - Stop auto-filling optional synthetic DOB/age/address fields unless `required=True`.
   - Improve `_verify_live_backlink_in_html` to inspect actual `<a>` tags and record `dofollow` vs `nofollow`/`ugc`.
5. **P2 — Automated QA Suite:**
   - Add offline local-HTTP + Playwright integration tests and security/log-redaction tests.

---

## 9. Exact Files That Need Modification (Phase 2)

- [app/agent/site_playbooks.py](file:///Volumes/HIKVISION/seo-automation/app/agent/site_playbooks.py)
- [app/agent/campaign_store.py](file:///Volumes/HIKVISION/seo-automation/app/agent/campaign_store.py)
- [app/agent/dom_planner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/dom_planner.py)
- [app/agent/runner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/runner.py)
- [app/agent/email_verifier.py](file:///Volumes/HIKVISION/seo-automation/app/agent/email_verifier.py)
- [app/authority/submission_classifier.py](file:///Volumes/HIKVISION/seo-automation/app/authority/submission_classifier.py)
- [app/web/server.py](file:///Volumes/HIKVISION/seo-automation/app/web/server.py)
- [app/commands/cli.py](file:///Volumes/HIKVISION/seo-automation/app/commands/cli.py)
- [tests/test_ondemand_and_web.py](file:///Volumes/HIKVISION/seo-automation/tests/test_ondemand_and_web.py) (and/or a dedicated `tests/test_agent_auth_e2e.py`)

---

## 10. Recommended Implementation Order

1. **Step 1:** Security fixes (`crypto.py` integration in `site_playbooks.py` & `campaign_store.py`, remove hardcoded fallback password, redact OTPs in `runner.py`, protect `/api/agent/*`).
2. **Step 2:** State machine & policy gate (`UNSUPPORTED`, `RATE_LIMITED`, `PENDING_REVIEW`, `PUBLISHED_NOFOLLOW` in `campaign_store.py` & `submission_classifier.py`).
3. **Step 3:** Login/Signup accuracy fixes (`LOGIN_TO_SIGNUP_ERROR_MARKERS`, `is_logged_in_screen`, `_wait_for_mail_verification` trigger, optional-field minimization, radio/combobox support in `dom_planner.py` & `runner.py`).
4. **Step 4:** Verification accuracy (`<a>` + `rel` attribute inspection) & HUD pre-submit confirmation.
5. **Step 5:** Automated Playwright + security QA test suite.

---

## 11. Risks & Backward Compatibility Considerations

- **Existing `agent_site_playbooks.json` & MongoDB documents:** Legacy records may contain plaintext `credentials` or `signup_password`. Phase 2 must include a transparent read-migration path (or decrypt-if-prefixed, re-encrypt-on-write) so existing playbooks do not break.
- **Task Status Enum Expansion:** Adding `RATE_LIMITED`, `UNSUPPORTED`, `PENDING_REVIEW`, and `PUBLISHED_NOFOLLOW` requires updating `_compute_task_summary` in `campaign_store.py` and the Web Dashboard UI status badges in `server.py` so unknown statuses don't fall back to `FAILED`.
- **`LINKPILOT_MASTER_KEY` Configuration:** If `crypto.py` is enforced, deployments still using the default key in `settings.py` must be warned or required to set `LINKPILOT_MASTER_KEY` in `.env`.
- **Existing 6 Agent Tests:** All 6 existing unit tests in `tests/test_ondemand_and_web.py` assert specific `plan_form_actions` and `classify_auth_screen` outputs; changes to `LOGIN_TO_SIGNUP_ERROR_MARKERS` and `is_logged_in_screen` must be validated against those fixtures immediately.
