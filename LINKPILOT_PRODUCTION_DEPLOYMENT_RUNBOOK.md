# LINKPILOT AI — PRODUCTION DEPLOYMENT RUNBOOK

**Version:** Phase 2.6  
**Note:** This runbook contains **no actual secret values**. Generate all secrets securely on the target host.

---

## 1. Required Environment Variables

| Variable | Requirement in Production | Purpose |
| :--- | :--- | :--- |
| `LINKPILOT_ENV` | `production` | Enforces `Secure` cookies, PBKDF2-SHA256 (>= 600k iterations), and strict startup validation |
| `LINKPILOT_MASTER_KEY` | 32-byte random base64 secret (no placeholders) | AES-256-GCM key for credential vault & MongoDB campaign secrets |
| `LINKPILOT_AGENT_API_TOKEN` | >= 16-char random token (distinct from admin token) | Worker authentication for `/api/agent/*` |
| `LINKPILOT_AGENT_ADMIN_TOKEN` | >= 16-char random token (distinct from worker token) | Separate administrator override token (`X-Admin-Token`) |
| `LINKPILOT_DASHBOARD_PASSWORD_HASH` | `pbkdf2_sha256$600000$<salt_hex>$<hash_hex>` | Web Dashboard login verification (plaintext `LINKPILOT_DASHBOARD_PASSWORD` is rejected in production) |
| `LINKPILOT_TRUSTED_PROXIES` | Comma-separated reverse-proxy IPs (e.g. `127.0.0.1`) | Controls which peers may supply `X-Forwarded-Proto` / `X-Forwarded-For` |
| `LINKPILOT_DASHBOARD_SESSION_TTL_SECONDS` | `3600` (default) | Dashboard session lifetime |

---

## 2. Secure Secret Generation Commands

```bash
# 1. Master Key (32-byte base64)
python3 -c "import secrets, base64; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"

# 2. Worker API Token & Separate Admin Token
python3 -c "import secrets; print(secrets.token_urlsafe(32))"

# 3. Dashboard Password Hash (PBKDF2-HMAC-SHA256, 600,000 iterations)
python3 -c "import getpass; from app.web.server import hash_dashboard_password; print(hash_dashboard_password(getpass.getpass('Dashboard Password: ')))"
```

---

## 3. HTTPS, Reverse Proxy & Single-Process Requirements

- **HTTPS Termination:** Terminate TLS at a reverse proxy (Nginx / Caddy / ALB) and list the proxy IP(s) in `LINKPILOT_TRUSTED_PROXIES`. Never expose plain HTTP directly to untrusted networks in production.
- **Single-Process Requirement:** `app/web/server.py` stores `_DASHBOARD_SESSIONS` and `_DASHBOARD_SESSION_SIGNING_KEY` in memory. Run a **single** `ThreadingHTTPServer` process; multi-worker deployments require an approved shared session store.

---

## 4. Startup & Shutdown Commands

```bash
# Pre-flight validation (fails closed on missing/weak config)
.venv/bin/python3 -c "from app.web.server import validate_startup_configuration; print(validate_startup_configuration(strict_production=True))"

# Start Web Server
HOST=127.0.0.1 PORT=8501 .venv/bin/python3 -m app.web.server

# Start Local Worker (uses LINKPILOT_AGENT_API_TOKEN / LP_AGENT_API_TOKEN from env)
./dataengine agent run --server https://your-domain.example --campaign latest
```
- **Graceful Shutdown:** Send `SIGTERM` / `SIGINT` (`Ctrl+C`) so `server.server_close()` runs and interrupted browser tasks return to `PENDING`.

---

## 5. Backup Schedule & Recovery Steps

- **SQLite (`data/linkpilot.db`):** Schedule daily online backups via `sqlite3.Connection.backup()` (never raw `cp` while writing), retain 14 days, and verify `PRAGMA integrity_check == [("ok",)]` and `PRAGMA foreign_key_check == []`.
- **Credential Vault (`data/agent_site_playbooks.json` + `data/agent_credential_vault.json`):** Back up together with `0o600` permissions whenever new playbooks are recorded.
- **Recovery:** Restore SQLite backup into a staging file, run `PRAGMA integrity_check`, and atomically swap only after verification. Restore both `agent_site_playbooks.json` and `agent_credential_vault.json` together using the matching `LINKPILOT_MASTER_KEY`.

---

## 6. Monitoring, Logging & Incident Response

- **Log Redaction:** `app/monitoring/logger.py` writes rotated logs to `data/logs/` with `redact_secrets()` active for passwords, tokens, OTPs, cookies, and `X-CSRF-Token`.
- **Incident Response:**
  1. **Suspected Token Compromise:** Rotate `LINKPILOT_AGENT_API_TOKEN` / `LINKPILOT_AGENT_ADMIN_TOKEN` and restart the server (immediately invalidates all dashboard sessions).
  2. **Suspected Master Key Compromise:** Stop workers, decrypt vault with old key into a staging vault encrypted with the new `LINKPILOT_MASTER_KEY`, verify round-trip decryption, and swap.
  3. **Brute-Force Login:** Monitor `429 Too Many Requests` on `/api/dashboard/login`.

---

## 7. Credential Migration Prerequisites & Rollback

- **Before Migration:** Set `LINKPILOT_MASTER_KEY`, verify `validate_startup_configuration()`, and confirm write permissions on `data/`.
- **Execute Migration:** Run `migrate_legacy_playbooks()` and `migrate_legacy_campaigns()` (both create backups before modifying records).
- **Rollback:** Restore `data/agent_site_playbooks.json.bak.<timestamp>` and MongoDB `agent_campaigns_backup` documents.

---

## 8. Pre-Deployment Acceptance Checklist

- [ ] `LINKPILOT_ENV=production` set
- [ ] `LINKPILOT_MASTER_KEY` replaced (no placeholder)
- [ ] `LINKPILOT_AGENT_API_TOKEN` and distinct `LINKPILOT_AGENT_ADMIN_TOKEN` set
- [ ] `LINKPILOT_DASHBOARD_PASSWORD_HASH` generated with `hash_dashboard_password()` (600k PBKDF2)
- [ ] `LINKPILOT_TRUSTED_PROXIES` configured behind HTTPS reverse proxy
- [ ] `validate_startup_configuration(strict_production=True)` returns `OK`
- [ ] Offline & E2E test suites pass
- [ ] Backup of `data/linkpilot.db` and `data/agent_site_playbooks.json` verified
