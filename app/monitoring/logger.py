"""
Structured logging module for LinkPilot Data Engine using Loguru.
Ensures token redaction, formatted outputs, and log file rotation.
"""
import sys
import re
from loguru import logger
from app.config.settings import settings

# Redaction patterns for tokens, secrets, passwords, OTPs, cookies, and auth headers
SECRET_PATTERNS = [
    re.compile(r"(Authorization:\s*Bearer\s+)[^\s'\"]+", re.IGNORECASE),
    re.compile(r"(X-API-Key:\s*)[^\s'\"]+", re.IGNORECASE),
    re.compile(r"(X-Admin-Token:\s*)[^\s'\"]+", re.IGNORECASE),
    re.compile(r"(X-CSRF-Token:\s*)[^\s'\"]+", re.IGNORECASE),
    re.compile(r"((?:Set-)?Cookie:\s*)[^\r\n]+", re.IGNORECASE),
    re.compile(r'(cookies?=["\']?)[^&\s\'";]+', re.IGNORECASE),
    re.compile(r'((?:lp_dash_session|csrf_token|session|sessionid|jsessionid|phpsessid|__secure-1psid|__secure-3psid|sapisid|apisid|sid)=["\']?)[^&\s\'";]+', re.IGNORECASE),
    re.compile(r"(apikey=)[^&\s'\"]+", re.IGNORECASE),
    re.compile(r"(api_key=)[^&\s'\"]+", re.IGNORECASE),
    re.compile(r"(client_secret=)[^&\s'\"]+", re.IGNORECASE),
    re.compile(r"(access_token=)[^&\s'\"]+", re.IGNORECASE),
    re.compile(r"(refresh_token=)[^&\s'\"]+", re.IGNORECASE),
    re.compile(r"(token=)[^&\s'\"]+", re.IGNORECASE),
    re.compile(r"(code=)[^&\s'\"]+", re.IGNORECASE),
    re.compile(r'(password=["\']?)[^&\s\'"]+', re.IGNORECASE),
    re.compile(r'(passwd=["\']?)[^&\s\'"]+', re.IGNORECASE),
    re.compile(r'(signup_password=["\']?)[^&\s\'"]+', re.IGNORECASE),
    re.compile(r'(imap_password=["\']?)[^&\s\'"]+', re.IGNORECASE),
    re.compile(r'(otp(?:_code)?=["\']?)[^&\s\'"]+', re.IGNORECASE),
    re.compile(r"(LINKPILOT_MASTER_KEY=)[^\s'\"]+", re.IGNORECASE),
    re.compile(r"(LINKPILOT_AGENT_API_TOKEN=)[^\s'\"]+", re.IGNORECASE),
    re.compile(r"(LINKPILOT_AGENT_ADMIN_TOKEN=)[^\s'\"]+", re.IGNORECASE),
    re.compile(r"(LINKPILOT_DASHBOARD_PASSWORD=)[^\s'\"]+", re.IGNORECASE),
    re.compile(r'("(?:signup_password|password|imap_password|otp_code|access_token|refresh_token|client_secret|cookie|cookies|session_id|sessionid|admin_token|api_token|csrf_token|lp_dash_session)"\s*:\s*")[^"]+(")', re.IGNORECASE),
]


def redact_secrets(message: str) -> str:
    """Redact sensitive tokens, passwords, OTPs, and cookies from log strings."""
    redacted = str(message or "")
    for idx, pattern in enumerate(SECRET_PATTERNS):
        if idx == len(SECRET_PATTERNS) - 1:
            redacted = pattern.sub(r"\g<1>[REDACTED]\g<2>", redacted)
        else:
            redacted = pattern.sub(r"\g<1>[REDACTED]", redacted)
    return redacted


def sanitize_exception(exc: BaseException) -> str:
    """Return a secret-redacted string representation of an exception."""
    return redact_secrets(str(exc))


def setup_logger():
    """Configure loguru logger with formatting and secret filtering."""
    logger.remove()

    def sink_filter(record):
        record["message"] = redact_secrets(record["message"])
        return True

    # Console stdout sink
    logger.add(
        sys.stderr,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="INFO",
        filter=sink_filter,
    )

    # File log sink
    log_dir = settings.DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        str(log_dir / "dataengine_{time:YYYY-MM-DD}.log"),
        rotation="50 MB",
        retention="14 days",
        level="DEBUG",
        filter=sink_filter,
    )


setup_logger()
__all__ = ["logger", "redact_secrets", "sanitize_exception"]
