import re

_REDACT_PATTERNS = [
    # MongoDB URIs with credentials
    (re.compile(r"""mongodb(?:\+srv)?://[^\s'"<>]+""", re.IGNORECASE), "mongodb://***REDACTED***"),
    # Telegram Bot API tokens
    (re.compile(r"\b\d{6,15}:[A-Za-z0-9_-]{30,}\b"), "***BOT_TOKEN_REDACTED***"),
    # Env var style secrets
    (re.compile(r"""(?i)(API_HASH|BOT_TOKEN|DATABASE_URL|MONGO_URI|SESSION_STRING|USER_SESSION|ACCESS_TOKEN|PASSWORD)\s*[:=]\s*[^\s'",;\}]+"""), r"\1=***REDACTED***"),
    # Pyrogram/cbgram long base64 session strings (typically 240+ chars of urlsafe base64)
    (re.compile(r"\b[A-Za-z0-9_-]{240,}={0,2}\b"), "***SESSION_STRING_REDACTED***"),
]


def sanitize_log_text(text: str) -> str:
    if not text:
        return ""
    out = text
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out
