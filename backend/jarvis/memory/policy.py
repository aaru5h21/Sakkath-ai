"""Privacy policy: decides what may be persisted and scrubs sensitive content.

JARVIS does **not** silently store secrets. Unless ``memory.store_sensitive``
is explicitly enabled, text matching a sensitive pattern is redacted before it
reaches the database, and turns judged to be credential-bearing are dropped
entirely.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Order matters: more specific first.
_SENSITIVE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("api_key", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,})\b")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}", re.I)),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("password_field", re.compile(r"\b(?:password|passwd|pwd|secret|otp|pin)\s*[:=]\s*\S+", re.I)),
    ("credit_card", re.compile(r"\b(?:\d[ -]?){13,16}\b")),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("phone", re.compile(r"\+\d{1,3}[ -]?\d{2,4}(?:[ -]?\d{2,4}){2,}")),
]

REDACTION = "[REDACTED]"


@dataclass(slots=True)
class PolicyDecision:
    store: bool
    text: str
    redacted: bool
    reasons: list[str]


class MemoryPolicy:
    def __init__(self, store_sensitive: bool = False) -> None:
        self.store_sensitive = store_sensitive

    def scan(self, text: str) -> tuple[str, list[str]]:
        """Return scrubbed text plus the list of categories that fired."""
        if self.store_sensitive:
            return text, []
        scrubbed = text
        reasons: list[str] = []
        for name, pattern in _SENSITIVE_PATTERNS:
            if pattern.search(scrubbed):
                reasons.append(name)
                scrubbed = pattern.sub(REDACTION, scrubbed)
        return scrubbed, reasons

    def decide(self, text: str) -> PolicyDecision:
        scrubbed, reasons = self.scan(text)
        if not text.strip():
            return PolicyDecision(store=False, text=text, redacted=False, reasons=["empty"])
        if not self.store_sensitive and reasons == ["password_field"]:
            # Whole-turn drop: a credential line usually means the whole message
            # is a secret exchange we should not keep at all.
            return PolicyDecision(store=False, text=scrubbed, redacted=True, reasons=reasons)
        return PolicyDecision(store=True, text=scrubbed, redacted=bool(reasons),
                              reasons=reasons)
