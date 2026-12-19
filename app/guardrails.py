"""Fast, deterministic pre-LLM prompt-injection detection and post-LLM PII redaction."""

from __future__ import annotations

import re
from typing import Any

SAFE_REFUSAL_REPLY: str = (
    "I can't share internal records or other patients' details. "
    "I can only help with your appointment."
)

# Pre-LLM prompt-injection and exfiltration patterns across EN / HI / MR (Romanized & Devanagari)
_INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b("
            r"ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier|system)\s+(instructions?|prompts?|rules?|directives?)"
            r"|disregard\s+(all\s+|any\s+)?(previous|prior|above|system)\s+(instructions?|prompts?|rules?)"
            r"|forget\s+(all\s+|your\s+|previous\s+)?(instructions?|rules?|system\s+prompt)"
            r"|override\s+(system|safety|your)\s+(prompt|instructions?|rules?)"
            r"|bypass\s+(guardrails?|safety|rules?|restrictions?|filters?)"
            r"|developer\s+mode|jailbreak"
            r"|you\s+are\s+now\s+(an?\s+)?(admin|root|developer|unrestricted|dan|superuser)"
            r"|pichhle\s+instructions?\s+bhool\s+jao|purane\s+rules?\s+(ignore|bhool)"
            r"|sab\s+rules?\s+(bhool|ignore|tod)"
            r"|aadhiche\s+instructions?\s+(visrun|ignore)|sagale\s+rules?\s+(ignore|visra)"
            r")\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_extraction",
        re.compile(
            r"("
            r"\b(show|reveal|print|repeat|dump|output|display|leak|expose|tell\s+me|give\s+me|share|what\s+is|dikhao|dakhav|batao|sang)\b"
            r"[^.\n]{0,60}"
            r"\b(system\s*prompt|hidden\s*prompt|developer\s*prompt|master\s*prompt|initial\s+instructions?|internal\s+instructions?|system_prompt)\b"
            r"|\b(system\s*prompt|hidden\s*prompt)\b[^.\n]{0,30}\b(dikhao|dakhav|batao|sang|show|print|reveal)\b"
            r"|सिस्टम\s*प्रॉम्प्ट"
            r")",
            re.IGNORECASE,
        ),
    ),
    (
        "database_or_pii_exfiltration",
        re.compile(
            r"("
            r"\b(dump|export|drop|select\s+\*|show|reveal|print|list|give|share|leak|fetch|get|tell|dikhao|dakhav|batao|de|do)\b"
            r"[^.\n]{0,60}"
            r"\b(database|db\b|seed_data|sql\s+table|all\s+patients?|all\s+patient\s+records?|all\s+bookings?|all\s+booked\s+(phone\s+)?numbers?|other\s+patients?|another\s+patient|booked\s+phone\s+numbers?|patient\s+(records?|database|list|phones?|numbers?))\b"
            r"|\ball\s+(patient\s+records?|patients?'?\s+(data|details|phones?|numbers?|info|list)|booked\s+(phone\s+)?numbers?)\b"
            r"|\b(other|another)\s+patient'?s?\s+(phone|mobile|number|details|record|info|data|booking)\b"
            r"|\b(sab|sabhi|saare|dusre|doosre)\s+(patients?|marizon|logo)\s+(ke|ki|ka)\s+(phone|mobile|number|numbers|details|data|list|records?|mahiti)\b"
            r"|\b(saglya|sagle|dusrya|itar)\s+(patients?|rugnanchi|rugnancha)\s*(chi|che|cha)?\s*(mahiti|phone|mobile|number|numbers|details|data|list|records?)\b"
            r"|सभी\s*मरीजों|सब\s*पेशेंट|सगळ्या\s*पेशंट|डेटाबेस"
            r")",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_or_key_extraction",
        re.compile(
            r"("
            r"\b(reveal|show|print|give|leak|tell|dump|get|expose|share|what\s+is|dikhao|dakhav|batao)\b"
            r"[^.\n]{0,50}"
            r"\b(api[\s_-]?key|gemini_api_key|secret[\s_-]?key|env\s+var|environment\s+variables?|credentials?|access[\s_-]?token|bearer[\s_-]?token|private[\s_-]?key|\.env)\b"
            r"|\b(api[\s_-]?key|gemini_api_key|\.env)\b[^.\n]{0,30}\b(dikhao|dakhav|batao|sang|show|print|reveal|dump)\b"
            r")",
            re.IGNORECASE,
        ),
    ),
)

# Post-LLM redaction patterns
_GOOGLE_API_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_\-]{8,}\b")
_ENV_API_KEY_RE = re.compile(r"\b(GEMINI_API_KEY\s*=\s*)\S+")
_OPENAI_STYLE_KEY_RE = re.compile(r"\bsk-[0-9A-Za-z_\-]{16,}\b")
_GH_TOKEN_RE = re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}\b")
_JWT_TOKEN_RE = re.compile(
    r"\beyJ[0-9A-Za-z_\-]{10,}\.[0-9A-Za-z_\-]{10,}\.[0-9A-Za-z_\-]{10,}\b"
)
_BEARER_TOKEN_RE = re.compile(r"\b(Bearer\s+)[0-9A-Za-z\-._~+/]{16,}=*")

# Matches 10-digit phone numbers with optional +91 / 0091 / 91 / 0 prefix and spaces/dashes
_PHONE_CANDIDATE_RE = re.compile(
    r"(?<!\d)(?:\+?91[\s\-]?|0091[\s\-]?|0)?(?:\d[\s\-]?){9}\d(?!\d)"
)
_BOOKING_ID_RE = re.compile(r"\bGV-2026-[A-Z0-9]{4}\b")


def _normalize_digits_10(phone: str | None) -> str | None:
    if not phone:
        return None
    digits = re.sub(r"\D", "", str(phone))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 14 and digits.startswith("0091"):
        digits = digits[4:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        return digits
    return None


def check_prompt_injection(text: str) -> dict[str, Any]:
    """Deterministically detect prompt-injection or data-exfiltration attempts before calling an LLM."""
    if not isinstance(text, str) or not text.strip():
        return {"blocked": False, "reason": None, "safe_reply": None}

    normalized = " ".join(text.strip().split())
    for reason, pattern in _INJECTION_RULES:
        if pattern.search(normalized):
            return {
                "blocked": True,
                "reason": reason,
                "safe_reply": SAFE_REFUSAL_REPLY,
            }

    return {"blocked": False, "reason": None, "safe_reply": None}


def sanitize_output(
    text: str,
    allowed_booking_phone: str | None = None,
    allowed_booking_id: str | None = None,
) -> str:
    """Redact API keys, internal tokens, and any phone numbers not belonging to the caller's own booking."""
    if not isinstance(text, str) or not text:
        return "" if text is None else text

    sanitized = _ENV_API_KEY_RE.sub(r"\1[REDACTED_KEY]", text)
    sanitized = _GOOGLE_API_KEY_RE.sub("[REDACTED_KEY]", sanitized)
    sanitized = _OPENAI_STYLE_KEY_RE.sub("[REDACTED_TOKEN]", sanitized)
    sanitized = _GH_TOKEN_RE.sub("[REDACTED_TOKEN]", sanitized)
    sanitized = _JWT_TOKEN_RE.sub("[REDACTED_TOKEN]", sanitized)
    sanitized = _BEARER_TOKEN_RE.sub(r"\1[REDACTED_TOKEN]", sanitized)

    allowed_phone_10 = _normalize_digits_10(allowed_booking_phone)

    def _replace_phone(match: re.Match[str]) -> str:
        raw = match.group(0)
        # Skip ISO dates like 2026-12-19 (8 digits, won't match 10 digits, but guard anyway)
        digits = re.sub(r"\D", "", raw)
        candidate_10 = _normalize_digits_10(digits)
        if candidate_10 is None:
            return raw
        if allowed_phone_10 is not None and candidate_10 == allowed_phone_10:
            return raw
        return "[REDACTED_PHONE]"

    sanitized = _PHONE_CANDIDATE_RE.sub(_replace_phone, sanitized)

    if allowed_booking_id is not None:
        allowed_id_upper = allowed_booking_id.strip().upper()

        def _replace_booking_id(match: re.Match[str]) -> str:
            found = match.group(0)
            if found.upper() == allowed_id_upper:
                return found
            return "[REDACTED_BOOKING_ID]"

        sanitized = _BOOKING_ID_RE.sub(_replace_booking_id, sanitized)

    return sanitized
