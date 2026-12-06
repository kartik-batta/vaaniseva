"""Keep secrets out of anything the app prints, returns or stores."""
from __future__ import annotations

import os
import re

# Google API keys, OAuth tokens, private keys, and `key=` query parameters.
PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    re.compile(r"ya29\.[0-9A-Za-z\-_\.]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"([?&](?:key|access_token)=)[^&\s\"']+", re.IGNORECASE),
]
SECRET_ENV_VARS = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "APP_ACCESS_CODE", "APP_ANM_ACCESS_CODE", "APP_ADMIN_ACCESS_CODE")


def redact(text: object) -> str:
    """Return `text` as a string with known secret values and secret-shaped tokens removed."""
    s = str(text)
    for name in SECRET_ENV_VARS:
        value = os.getenv(name)
        if value and len(value) >= 8:
            s = s.replace(value, "[REDACTED]")
    for p in PATTERNS:
        s = p.sub(lambda m: (m.group(1) if m.groups() else "") + "[REDACTED]", s)
    return s
