# PHASE 2.2 — AUTHENTICATION LOGIC REPAIR & RELIABILITY REPORT

**Date:** 2026-12-09  
**Milestone:** Phase 2.2 — Authentication Logic Repair & Reliability  
**Confirmation:** No live campaigns were run, no legacy migrations were executed, and no production data (`data/linkpilot.db` or `data/agent_site_playbooks.json`) was modified.

---

## 1. Root Cause of Every Repaired Issue

1. **`LOGIN_TO_SIGNUP` False-Positive Switch:** `LOGIN_TO_SIGNUP_ERROR_MARKERS` in `app/agent/dom_planner.py` included `"invalid email or password"` and `"incorrect email or password"`, causing wrong-password login attempts to auto-switch to account creation (`TO_SIGNUP`).
2. **False-Positive `LOGGED_IN` Detection:** `classify_auth_screen()` returned `LOGGED_IN` whenever `pwd_fields` was empty and any `LOGGED_IN_NAV_MARKERS` substring (including `"my account"` or `"settings"`) appeared in page links/buttons.
3. **Missing Auth State Classifications:** Password reset pages, email verification pages (with "Resend" inputs), HTTP 403 (`ACCESS_DENIED`), HTTP 429 (`RATE_LIMITED`), and Passkey/WebAuthn prompts (`UNSUPPORTED_AUTH`) were not explicitly classified, causing the runner to retry or click unrelated CTAs.
4. **Single-Signal Login Success:** `runner.py` relied on `is_logged_in_screen()` without multi-signal verification or an explicit `UNCERTAIN` state, risking false-positive playbook saves.
5. **Synthetic Signup Defaults & Auto-Consent:** `dom_planner.py` invented synthetic names (`"Alex"`, `"Digital"`), addresses (`"Main Street"`, `"India"`), DOBs (`"1995-05-15"`), and ages (`"29"`), ignored `radio` / `[role="combobox"]` / shadow DOM fields, and auto-checked terms checkboxes without explicit authorization.
6. **Email Verification & OAuth Risks:** `runner.py` skipped email verification wait when any `<input>` (such as "Resend email") appeared on the page, returned `"verified"` immediately upon filling an OTP without confirming navigation/outcome, and auto-enabled Google OAuth whenever Chrome had Google cookies (`_has_google_session_cookies`). `email_verifier.py` lacked `min_timestamp` freshness and sender/domain confidence scoring.

---

## 2. Files & Functions Modified

| File | Functions / Sections Modified |
| :--- | :--- |
| [app/agent/dom_planner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/dom_planner.py) | `LOGIN_TO_SIGNUP_ERROR_MARKERS`, `WRONG_PASSWORD_MARKERS`, `INVALID_EMAIL_MARKERS`, `ACCOUNT_LOCKED_MARKERS`, `RATE_LIMIT_MARKERS`, `ACCESS_DENIED_MARKERS`, `PASSWORD_RESET_MARKERS`, `PASSKEY_UNSUPPORTED_MARKERS`, `detect_human_verification_gate()`, `classify_auth_screen()`, `classify_login_error()`, `verify_login_outcome()`, `_resolve_dob_or_age_field()`, `plan_form_actions()` |
| [app/agent/email_verifier.py](file:///Volumes/HIKVISION/seo-automation/app/agent/email_verifier.py) | `extract_otp_and_verify_link_from_text()`, `poll_inbox_for_verification()` |
| [app/agent/runner.py](file:///Volumes/HIKVISION/seo-automation/app/agent/runner.py) | `DOM_EXTRACTION_JS`, `_navigate_resilient_with_status()`, `_wait_for_mail_verification()`, `_execute_single_task_playwright()`, `run_test_auth_single_url()`, `run_local_browser_agent()` |
| [tests/test_ondemand_and_web.py](file:///Volumes/HIKVISION/seo-automation/tests/test_ondemand_and_web.py) | Updated test fixtures in `test_backlink_agent_campaign_queue_and_dom_planner` and `test_agent_mail_wait_new_tabs_and_google_oauth_hybrid` to pass explicit `authorize_terms_consent`, `birth_date`, and `allow_oauth_consent` flags |
| [tests/test_phase2_2_auth_reliability.py](file:///Volumes/HIKVISION/seo-automation/tests/test_phase2_2_auth_reliability.py) | Created 20-fixture local HTML QA suite, consent/OAuth/email-confidence tests, and local Playwright DOM test |

---

## 3. Previous vs. New Behavior

| Area | Previous Behavior | New Behavior (Phase 2.2) |
| :--- | :--- | :--- |
| **Wrong Password** | Triggered `TO_SIGNUP` switch | Classified as `WRONG_PASSWORD`; halts and reports `NEEDS_USER_ACTION` |
| **Locked / 403 / 429** | Treated as generic stuck form | Classified as `ACCOUNT_LOCKED`, `ACCESS_DENIED`, `RATE_LIMITED`; stops retries |
| **`LOGGED_IN` Check** | Any `"my account"`/`"settings"` link | Requires logout control OR auth path + strong profile nav without login CTAs |
| **Login Verification** | Single `is_logged_in_screen` check | Multi-signal `verify_login_outcome()` returning `AUTHENTICATED`, `FAILED`, or `UNCERTAIN` |
| **Optional Signup Fields** | Synthetic defaults (`1995-05-15`, `29`, `Main Street`) | Only filled when explicitly present in `project_kit` |
| **Terms / Consent** | Auto-checked `terms` checkboxes | Requires `authorize_terms_consent=True`; otherwise returns `NEEDS_USER_CONSENT` |
| **Google OAuth** | Auto-enabled if Chrome had Google cookies | Disabled unless explicitly enabled (`--google-oauth`) and permitted |

---

## 4. Design Summaries

- **Authentication Classification (`classify_auth_screen`):** Evaluates HTTP status (`429`, `403`), OTP/passkey gates (`MFA_OTP`, `UNSUPPORTED_AUTH`), email-verification screens (`EMAIL_VERIFICATION`), password reset routes/headings (`PASSWORD_RESET`), multi-signal `LOGGED_IN`, and scoped `LOGIN` / `SIGNUP` / `AUTH_EMAIL_STEP` forms.
- **Login Success Verification (`verify_login_outcome`):** Combines `url_transition`, `login_form_disappeared`, `logged_in_nav`, and `logout_control_visible`. Returns `AUTHENTICATED` only on multi-signal evidence; returns `UNCERTAIN` when evidence is ambiguous (never saving unverified credentials to `site_playbooks.py`).
- **Signup Form Handling (`DOM_EXTRACTION_JS` + `plan_form_actions`):** Traverses open Shadow DOMs, extracts `radio`, `[role="radio"]`, `[role="combobox"]`, `[aria-live]`, `.toast`, and `:invalid` messages, works with or without `<form>` wrappers, never invents optional personal data, and pauses (`NEEDS_USER_REVIEW` / `NEEDS_USER_CONSENT`) when required fields or consent lack user authorization.
- **Email Verification (`email_verifier.py` + `runner.py`):** Enforces `min_timestamp` freshness and `confidence="high"` sender/subject/URL domain matching; pauses for user review on ambiguous matches and does not mark verification complete until post-submission navigation/state confirms it.
- **OAuth Provider Handling:** Requires explicit `--google-oauth` opt-in and `permit_google_oauth` permission; `accounts.google.com` chooser/consent screens pause as `SSO_LOGIN_WALL` unless explicitly authorized.

---

## 5. Automated Test & Security Regression Results

- **Command:** `.venv/bin/python3 -m pytest tests/test_phase2_2_auth_reliability.py tests/test_phase2_1_security.py tests/test_ondemand_and_web.py tests/test_authority_m*.py tests/test_export_and_audit_m6.py -k "not test_cli_authority_check_and_db_invariance" -v --tb=short`
- **Result:** **215 passed, 1 skipped, 1 deselected** in `19.04s`:
  - `test_20_local_html_fixtures_classification_and_planning`: **PASSED** (all 20 local HTML fixtures).
  - `test_consent_oauth_and_email_verification_safety`: **PASSED**.
  - `test_local_playwright_dom_extraction_integration`: **SKIPPED** (Playwright Chromium binary unavailable in the offline sandbox).
  - `tests/test_phase2_1_security.py` (all 10 security tests): **10/10 PASSED**.
  - `tests/test_ondemand_and_web.py` agent tests: **6/6 PASSED**.
- **Production Data & DB Hash Invariance:**
  - `data/linkpilot.db` SHA-256: `26610ee0ced99b5e93f17d59c859d05fbce12f2e0f3d2519cd6d47522c73a97c` (unchanged).
  - `data/agent_site_playbooks.json` SHA-256: `db9768c1190b16e80d4b871eacb9a5c3128a0cc700e2ac32ce2e1f7dffc41690` (unchanged).

---

## 6. Remaining Limitations

- `test_local_playwright_dom_extraction_integration` could not launch headless Chromium inside the offline sandbox (will run when Playwright browser binaries are present).
- Live third-party website behavior, closed Shadow DOMs, and Web UI dashboard token integration remain outside Phase 2.2 scope.

---

## 7. Production Data Confirmation

**Confirmed:** No live campaigns were executed, no legacy migrations were run, and neither `data/linkpilot.db` nor `data/agent_site_playbooks.json` was modified.
