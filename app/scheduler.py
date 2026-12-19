"""Deterministic slot engine, bucket negotiation, and atomic booking backed by seed_data.json."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from datetime import date as dt_date
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import app.config as app_config
from app.config import SEED_DATA_PATH

IST = ZoneInfo("Asia/Kolkata")

BUCKET_ORDER: tuple[str, ...] = ("morning", "noon", "evening")
DEFAULT_DOCTOR_SLOT_CAPACITY: int = 4
DEFAULT_RADIOLOGY_SLOT_CAPACITY: int = 1

_WEEKDAY_MR: dict[str, str] = {
    "Monday": "सोमवार",
    "Tuesday": "मंगळवार",
    "Wednesday": "बुधवार",
    "Thursday": "गुरुवार",
    "Friday": "शुक्रवार",
    "Saturday": "शनिवार",
    "Sunday": "रविवार",
}

_WEEKDAY_HI: dict[str, str] = {
    "Monday": "सोमवार",
    "Tuesday": "मंगलवार",
    "Wednesday": "बुधवार",
    "Thursday": "गुरुवार",
    "Friday": "शुक्रवार",
    "Saturday": "शनिवार",
    "Sunday": "रविवार",
}


def get_today_ist() -> str:
    """Return today's ISO date in Asia/Kolkata (IST), with optional DEMO_TODAY override for tests."""
    override = os.getenv("DEMO_TODAY", "").strip() or getattr(app_config, "DEMO_TODAY", "").strip()
    if override:
        try:
            return dt_date.fromisoformat(override).isoformat()
        except ValueError:
            pass
    return datetime.now(IST).date().isoformat()


def get_rolling_week_dates(
    start_date: str | dt_date | None = None,
    days: int = 7,
) -> list[str]:
    """Return `days` consecutive ISO dates starting from `start_date` (defaults to get_today_ist())."""
    if start_date is None:
        base = dt_date.fromisoformat(get_today_ist())
    elif isinstance(start_date, dt_date):
        base = start_date
    else:
        base = dt_date.fromisoformat(start_date.strip())
    return [(base + timedelta(days=offset)).isoformat() for offset in range(max(1, days))]


def get_date_info(date_str: str) -> dict[str, str]:
    """Return exact weekday and Marathi/Hindi weekday labels for an ISO YYYY-MM-DD date."""
    try:
        parsed = dt_date.fromisoformat(date_str.strip())
        weekday = parsed.strftime("%A")
        return {
            "date": parsed.isoformat(),
            "weekday": weekday,
            "weekday_mr": _WEEKDAY_MR.get(weekday, weekday),
            "weekday_hi": _WEEKDAY_HI.get(weekday, weekday),
        }
    except ValueError:
        return {
            "date": date_str,
            "weekday": "",
            "weekday_mr": "",
            "weekday_hi": "",
        }


_PROVIDER_DEVANAGARI_ALIASES: dict[str, str] = {
    "कुलकर्णी": "doc_cardio_01",
    "रोहन कुलकर्णी": "doc_cardio_01",
    "डॉ. कुलकर्णी": "doc_cardio_01",
    "डॉ. रोहन कुलकर्णी": "doc_cardio_01",
    "देशमुख": "doc_ortho_01",
    "स्नेहा देशमुख": "doc_ortho_01",
    "डॉ. देशमुख": "doc_ortho_01",
    "डॉ. स्नेहा देशमुख": "doc_ortho_01",
    "शर्मा": "doc_pedia_01",
    "अमित शर्मा": "doc_pedia_01",
    "डॉ. शर्मा": "doc_pedia_01",
    "डॉ. अमित शर्मा": "doc_pedia_01",
    "जोशी": "doc_gen_01",
    "मीरा जोशी": "doc_gen_01",
    "डॉ. जोशी": "doc_gen_01",
    "डॉ. मीरा जोशी": "doc_gen_01",
    "पाटील": "doc_rad_01",
    "विक्रम पाटील": "doc_rad_01",
    "डॉ. पाटील": "doc_rad_01",
    "डॉ. विक्रम पाटील": "doc_rad_01",
    "एमआरआय": "rad_mri_01",
    "एमआरआई": "rad_mri_01",
    "सीटी स्कॅन": "rad_ct_01",
    "सीटी स्कैन": "rad_ct_01",
    "सोनोग्राफी": "rad_usg_01",
    "अल्ट्रासाऊंड": "rad_usg_01",
    "एक्स-रे": "rad_xray_01",
    "एक्स रे": "rad_xray_01",
}

_DEVANAGARI_AND_COLLOQUIAL_EXPANSIONS: tuple[tuple[str, str], ...] = (
    ("छाती दुखते", "chhati dukhte chest pain"),
    ("छातीत दुखते", "chhati dukhte chest pain"),
    ("सीने में दर्द", "chhati mein dard chest pain"),
    ("छाती में दर्द", "chhati mein dard chest pain"),
    ("दिल की धड़कन", "dil ki dhadkan heart palpitations"),
    ("सांस फूलना", "saans phoolna breathlessness"),
    ("पोट दुखते", "pet dukhte stomach pain"),
    ("पोटात दुखते", "pet dukhte stomach pain"),
    ("पेट दुखते", "pet dukhte stomach pain"),
    ("पेट में दर्द", "pet dukhte stomach pain"),
    ("गुडघा दुखतो", "gudgha dukhto knee pain"),
    ("घुटने में दर्द", "ghutne mein dard knee pain"),
    ("कंबर दुखते", "kamar dukhte back pain"),
    ("कमर में दर्द", "kamar dukhte back pain"),
    ("कमर दर्द", "kamar dukhte back pain"),
    ("सांधेदुखी", "sandhedukhi joint pain"),
    ("मुलाला ताप", "mulala taap child fever"),
    ("मुलीला ताप", "mulala taap child fever"),
    ("बच्चे को बुखार", "bacche ko bukhar child fever"),
    ("लसीकरण", "laskaran vaccination"),
    ("ताप", "taap fever"),
    ("बुखार", "bukhar fever"),
    ("सर्दी", "sardi cold"),
    ("खोकला", "khansi cough"),
    ("खांसी", "khansi cough"),
    ("डोके दुखते", "doke dukhte headache"),
    ("सिर दर्द", "sir dard headache"),
    ("अंगदुखी", "angdukhi body pain"),
    ("सोनोग्राफी", "sonography usg"),
    ("एमआरआय", "mri"),
    ("एमआरआई", "mri"),
    ("सीटी स्कॅन", "ct scan"),
    ("सीटी स्कैन", "ct scan"),
    ("एक्स-रे", "xray"),
    ("एक्स रे", "xray"),
    ("potaat dukhte", "pet dukhte stomach pain"),
    ("potat dukhte", "pet dukhte stomach pain"),
    ("pet mein dard", "pet dukhte stomach pain"),
    ("pet dard", "pet dukhte stomach pain"),
    ("chhatit dukhte", "chhati dukhte chest pain"),
    ("chhati madhe dukhte", "chhati dukhte chest pain"),
    ("seene mein dard", "chhati mein dard chest pain"),
    ("sine mein dard", "chhati mein dard chest pain"),
    ("khokla", "khansi cough"),
    ("doke dukhtay", "doke dukhte headache"),
    ("kamar dard", "kamar dukhte back pain"),
    ("ghutne dard", "ghutne mein dard knee pain"),
    ("mulila taap", "mulala taap child fever"),
)

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "the", "and", "or", "for", "with", "of", "in", "on", "to", "my",
        "i", "me", "have", "having", "is", "am", "are", "been", "since", "today",
        "tomorrow", "please", "want", "need", "book", "appointment", "doctor",
        "hai", "hain", "ho", "raha", "rahi", "rahe", "mein", "me", "ko", "ki", "ka",
        "ke", "se", "aur", "mujhe", "mera", "meri", "mere", "aaj", "kal", "chahiye",
        "aahe", "ahe", "aahet", "mala", "mazha", "mazi", "maze", "madhe", "ani",
        "aani", "pan", "hota", "hoti", "hotay", "udya", "karaycha", "karu",
    }
)

_GENERIC_SYMPTOM_TOKENS: frozenset[str] = frozenset(
    {
        "pain", "ache", "dukhte", "dukhto", "dukhtay", "dard", "issue", "problem",
        "scan", "report", "review", "consult", "check", "checkup", "test",
    }
)

_RADIOLOGY_INTENT_TERMS: frozenset[str] = frozenset(
    {
        "mri", "ct", "cat", "usg", "ultrasound", "sonography", "sono",
        "xray", "x-ray", "scan", "imaging", "radiology",
    }
)

_EMERGENCY_PATTERNS: tuple[str, ...] = (
    "severe bleeding",
    "heavy bleeding",
    "fainting",
    "fainted",
    "unconscious",
    "not breathing",
    "heart attack",
    "crushing chest pain",
    "chest pain right now",
    "sudden blindness",
    "vision loss",
    "lost vision",
    "cant see",
    "can t see",
    "leg weakness",
    "weakness in leg",
    "weakness in my leg",
    "paralysis",
    "breathing trouble",
    "difficulty breathing",
    "shortness of breath",
    "stroke",
)

_UNAVAILABLE_DOCTOR_SPECIALTIES: tuple[str, ...] = (
    "neurologist",
    "neurosurgeon",
    "neurology",
    "brain specialist",
    "dermatologist",
    "skin specialist",
    "ent specialist",
    "psychiatrist",
    "ophthalmologist",
    "eye specialist",
    "gynecologist",
    "urologist",
    "oncologist",
)

_WINDOW_ALIASES: dict[str, str] = {
    "morning": "morning",
    "am": "morning",
    "sakali": "morning",
    "sakal": "morning",
    "subah": "morning",
    "savere": "morning",
    "noon": "noon",
    "afternoon": "noon",
    "midday": "noon",
    "dupari": "noon",
    "dupar": "noon",
    "dophar": "noon",
    "dopahar": "noon",
    "evening": "evening",
    "pm": "evening",
    "night": "evening",
    "sandhyakali": "evening",
    "sandhyakal": "evening",
    "shaam": "evening",
    "sham": "evening",
}


def normalize_time(time_str: str) -> str:
    """Normalize HH:MM strings (e.g. '9:30' -> '09:30')."""
    cleaned = time_str.strip()
    parts = cleaned.split(":")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return f"{int(parts[0]):02d}:{int(parts[1]):02d}"
    return cleaned


def classify_bucket(time_str: str, fallback_bucket: str | None = None) -> str:
    """Classify a 24-hour HH:MM time into morning (<12:00), noon (12:00-14:30), or evening (>15:00)."""
    norm = normalize_time(time_str)
    parts = norm.split(":")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        minutes = int(parts[0]) * 60 + int(parts[1])
        if minutes < 12 * 60:
            return "morning"
        if 12 * 60 <= minutes <= 14 * 60 + 30:
            return "noon"
        if minutes > 15 * 60:
            return "evening"
    if fallback_bucket in BUCKET_ORDER:
        return fallback_bucket
    return "evening"


def normalize_window(preferred_window: str | None) -> str | None:
    """Normalize a user's preferred window label to morning/noon/evening."""
    if not preferred_window:
        return None
    key = preferred_window.strip().lower()
    return _WINDOW_ALIASES.get(key)


def _mask_phone(phone: str | None) -> str:
    """Mask all but the last 4 digits of a phone number."""
    if not phone:
        return ""
    s = str(phone).strip()
    if len(s) <= 4:
        return s
    return ("•" * max(0, len(s) - 4)) + s[-4:]


def _normalize_indian_phone(phone: Any) -> str | None:
    """Normalize an Indian mobile number to 10 digits or return None if invalid."""
    if phone is None or isinstance(phone, bool):
        return None
    if not isinstance(phone, (str, int)):
        return None

    raw = str(phone).strip()
    if not raw:
        return None

    # Strip spaces, dashes, parentheses, and dots
    compact = re.sub(r"[\s\-().]+", "", raw)
    if compact.startswith("+91"):
        compact = compact[3:]
    elif compact.startswith("0091"):
        compact = compact[4:]

    if not compact.isdigit():
        return None

    if len(compact) == 12 and compact.startswith("91"):
        compact = compact[2:]
    elif len(compact) == 11 and compact.startswith("0"):
        compact = compact[1:]

    if re.fullmatch(r"[6-9]\d{9}", compact):
        return compact
    return None


def validate_phone_number(phone: Any) -> dict[str, Any]:
    """Immediately validate an Indian 10-digit mobile number after stripping +91/spaces/dashes."""
    raw = "" if phone is None else str(phone).strip()
    digits_only = re.sub(r"\D", "", raw)
    normalized = _normalize_indian_phone(phone)
    if normalized is None:
        return {
            "valid": False,
            "normalized_phone": None,
            "digit_count": len(digits_only),
            "message": (
                f"Received {len(digits_only)} digits; please provide a valid 10-digit "
                f"Indian mobile number (starting with 6-9)."
            ),
        }
    return {
        "valid": True,
        "normalized_phone": normalized,
        "digit_count": 10,
        "message": "Valid 10-digit Indian mobile number.",
    }


def validate_intake(
    patient_name: Any,
    age: Any,
    location: Any,
    phone: Any,
) -> dict[str, Any]:
    """Validate and normalize patient intake fields before committing a booking."""
    missing_fields: list[str] = []
    errors: dict[str, str] = {}
    normalized: dict[str, Any] = {}

    # 1. patient_name: non-empty string containing alphabetic characters
    if isinstance(patient_name, str):
        cleaned_name = " ".join(patient_name.strip().split())
    else:
        cleaned_name = ""
    if len(cleaned_name) < 2 or not any(ch.isalpha() for ch in cleaned_name):
        missing_fields.append("patient_name")
        errors["patient_name"] = "patient's full name"
    else:
        normalized["patient_name"] = cleaned_name

    # 2. age: integer in [1, 120]
    parsed_age: int | None = None
    if isinstance(age, bool) or age is None:
        parsed_age = None
    elif isinstance(age, int):
        parsed_age = age
    elif isinstance(age, str) and re.fullmatch(r"\s*\d+\s*", age):
        parsed_age = int(age.strip())

    if parsed_age is None or not (1 <= parsed_age <= 120):
        missing_fields.append("age")
        errors["age"] = "valid age (1-120)"
    else:
        normalized["age"] = parsed_age

    # 3. location: non-empty string
    if isinstance(location, str):
        cleaned_location = " ".join(location.strip().split())
    else:
        cleaned_location = ""
    if len(cleaned_location) < 2 or not any(ch.isalpha() for ch in cleaned_location):
        missing_fields.append("location")
        errors["location"] = "area/location in Pune"
    else:
        normalized["location"] = cleaned_location

    # 4. phone: 10-digit Indian mobile number
    normalized_phone = _normalize_indian_phone(phone)
    if normalized_phone is None:
        missing_fields.append("phone")
        errors["phone"] = "10-digit Indian mobile number"
    else:
        normalized["phone"] = normalized_phone

    if missing_fields:
        prompts = ", ".join(errors[f] for f in missing_fields)
        return {
            "valid": False,
            "missing_fields": missing_fields,
            "errors": errors,
            "normalized": normalized,
            "message": f"Please ask the patient for: {prompts}.",
        }

    return {
        "valid": True,
        "missing_fields": [],
        "errors": {},
        "normalized": normalized,
        "message": "Intake details are complete and valid.",
    }


def _expand_symptom_text(symptoms_text: str) -> str:
    """Normalize and expand Marathi/Hindi/Minglish/Hinglish symptom text for matching."""
    lowered = symptoms_text.strip().lower()
    expansions: list[str] = [lowered]
    for source, target in _DEVANAGARI_AND_COLLOQUIAL_EXPANSIONS:
        if source in lowered:
            expansions.append(target)
    combined = " ".join(expansions)
    combined = re.sub(r"[^\w\s-]", " ", combined)
    return re.sub(r"\s+", " ", combined).strip()


def _phrase_in_text(phrase: str, text: str) -> bool:
    escaped = re.escape(phrase.strip().lower())
    return re.search(rf"(?<!\w){escaped}(?!\w)", text) is not None


def _extract_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", text.lower())
        if len(tok) >= 2 and tok not in _STOPWORDS
    }


class Scheduler:
    """Thread-safe deterministic appointment scheduler backed by data/seed_data.json."""

    def __init__(self, seed_path: Path | str = SEED_DATA_PATH) -> None:
        self._seed_path = Path(seed_path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        self._bookings: dict[str, dict[str, Any]] = {}
        self._booking_counter: int = 0
        self.reset()

    def reset(self) -> None:
        """Reload initial seed state and clear in-memory bookings."""
        with self._lock:
            raw = json.loads(self._seed_path.read_text(encoding="utf-8"))
            self._data = copy.deepcopy(raw)
            self._bookings = {}
            self._booking_counter = 0

    @property
    def hospital_name(self) -> str:
        return self._data.get("hospital", "Sahyadri Multi-Specialty Hospital, Pune")

    @property
    def demo_today(self) -> str:
        return get_today_ist()

    @staticmethod
    def _default_slots_template(ptype: str) -> list[dict[str, Any]]:
        if ptype == "radiology":
            return [
                {"time": "09:00", "bucket": "morning", "capacity": DEFAULT_RADIOLOGY_SLOT_CAPACITY, "booked": False, "patient": None},
                {"time": "13:00", "bucket": "noon", "capacity": DEFAULT_RADIOLOGY_SLOT_CAPACITY, "booked": False, "patient": None},
                {"time": "16:00", "bucket": "evening", "capacity": DEFAULT_RADIOLOGY_SLOT_CAPACITY, "booked": False, "patient": None},
            ]
        return [
            {"time": "09:30", "bucket": "morning", "capacity": DEFAULT_DOCTOR_SLOT_CAPACITY, "booked": False, "patient": None},
            {"time": "12:30", "bucket": "noon", "capacity": DEFAULT_DOCTOR_SLOT_CAPACITY, "booked": False, "patient": None},
            {"time": "16:30", "bucket": "evening", "capacity": DEFAULT_DOCTOR_SLOT_CAPACITY, "booked": False, "patient": None},
        ]

    def _ensure_date_slots(
        self, provider: dict[str, Any], ptype: str, date_str: str
    ) -> list[dict[str, Any]] | None:
        """Return existing slots for date_str, or auto-provision defaults if inside the rolling 7-day window."""
        if date_str in provider.get("unavailable_dates", {}):
            return []
        slots_map = provider.setdefault("slots", {})
        if date_str in slots_map:
            return slots_map[date_str]
        if date_str in get_rolling_week_dates():
            slots_map[date_str] = self._default_slots_template(ptype)
            return slots_map[date_str]
        return None

    def _find_provider(self, provider_id: str) -> tuple[dict[str, Any] | None, str | None]:
        """Resolve a provider by exact ID, or case-insensitive/Devanagari/fuzzy name or alias."""
        raw_query = " ".join(provider_id.strip().split())
        query = raw_query.lower()
        if not query:
            return None, None

        # 0. Exact Devanagari / transliterated alias lookup
        for alias_text, mapped_id in _PROVIDER_DEVANAGARI_ALIASES.items():
            if alias_text in raw_query:
                for category, ptype in (("doctors", "doctor"), ("radiology", "radiology")):
                    for item in self._data.get(category, []):
                        if item["id"] == mapped_id:
                            return item, ptype

        # 1. Exact ID match
        for category, ptype in (("doctors", "doctor"), ("radiology", "radiology")):
            for item in self._data.get(category, []):
                if item["id"].lower() == query:
                    return item, ptype

        # 2. Substring / alias match (strip common honorifics like "dr.", "doctor")
        cleaned_query = re.sub(r"\b(dr\.?|doctor)\b", "", query).strip()
        for category, ptype in (("doctors", "doctor"), ("radiology", "radiology")):
            for item in self._data.get(category, []):
                name_l = item["name"].lower()
                if name_l == query or query in name_l or (cleaned_query and cleaned_query in name_l):
                    return item, ptype
                if any(alias.lower() == query or (cleaned_query and alias.lower() == cleaned_query) for alias in item.get("aliases", [])):
                    return item, ptype

        # 3. Token-overlap fuzzy match against provider name + aliases
        q_tokens = {t for t in re.findall(r"[a-z0-9]+", cleaned_query) if len(t) >= 2}
        if q_tokens:
            best_match: tuple[int, dict[str, Any] | None, str | None] = (0, None, None)
            for category, ptype in (("doctors", "doctor"), ("radiology", "radiology")):
                for item in self._data.get(category, []):
                    p_tokens = set(re.findall(r"[a-z0-9]+", item["name"].lower()))
                    for alias in item.get("aliases", []):
                        p_tokens |= set(re.findall(r"[a-z0-9]+", alias.lower()))
                    overlap = len(q_tokens & p_tokens)
                    if overlap > best_match[0]:
                        best_match = (overlap, item, ptype)
            if best_match[0] > 0:
                return best_match[1], best_match[2]
        return None, None

    def get_provider(self, provider_id: str) -> dict[str, Any] | None:
        with self._lock:
            provider, ptype = self._find_provider(provider_id)
            if provider is None:
                return None
            result = copy.deepcopy(provider)
            result["provider_type"] = ptype
            return result

    def list_providers(self) -> dict[str, Any]:
        with self._lock:
            rolling_dates = get_rolling_week_dates()
            for category, ptype in (("doctors", "doctor"), ("radiology", "radiology")):
                for item in self._data.get(category, []):
                    for d in rolling_dates:
                        self._ensure_date_slots(item, ptype, d)
            return {
                "hospital": self.hospital_name,
                "today": rolling_dates[0],
                "demo_today": rolling_dates[0],
                "available_dates": rolling_dates,
                "doctors": copy.deepcopy(self._data.get("doctors", [])),
                "radiology": copy.deepcopy(self._data.get("radiology", [])),
            }

    def get_booking(self, booking_id: str) -> dict[str, Any] | None:
        key = booking_id.strip().upper()
        with self._lock:
            booking = self._bookings.get(key)
            return copy.deepcopy(booking) if booking is not None else None

    def list_bookings(self) -> list[dict[str, Any]]:
        with self._lock:
            return [copy.deepcopy(b) for b in self._bookings.values()]

    @staticmethod
    def _sign_qr_payload(payload: dict[str, str]) -> str:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hmac.new(
            b"gavion-vaani-qr-2026",
            canonical.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:16]

    def checkin_booking(self, booking_id: str) -> dict[str, Any]:
        """Transition a booking from CONFIRMED to CHECKED_IN idempotently."""
        key = booking_id.strip().upper()
        with self._lock:
            booking = self._bookings.get(key)
            if booking is None:
                return {
                    "ok": False,
                    "error": "booking_not_found",
                    "message": f"Booking '{booking_id}' was not found.",
                }

            if booking.get("status") == "CHECKED_IN":
                return {
                    "ok": True,
                    "status": "ALREADY_CHECKED_IN",
                    "booking_id": booking["booking_id"],
                    "arrived_at": booking.get("arrived_at"),
                    "booking": copy.deepcopy(booking),
                    "message": f"Booking {booking['booking_id']} is already checked in.",
                }

            arrived_at = datetime.now(timezone.utc).isoformat()
            booking["status"] = "CHECKED_IN"
            booking["arrived_at"] = arrived_at
            return {
                "ok": True,
                "status": "CHECKED_IN",
                "booking_id": booking["booking_id"],
                "arrived_at": arrived_at,
                "booking": copy.deepcopy(booking),
                "message": f"Checked in {booking['patient_name']} for {booking['provider_name']}.",
            }

    def set_booking_uid(self, booking_id: str, uid: str) -> None:
        key = booking_id.strip().upper()
        with self._lock:
            if key in self._bookings:
                self._bookings[key]["uid"] = uid

    def set_booking_symptoms(self, booking_id: str, symptoms: str) -> None:
        key = booking_id.strip().upper()
        with self._lock:
            if key in self._bookings and symptoms:
                self._bookings[key]["symptoms"] = symptoms

    def complete_booking(
        self,
        booking_id: str,
        prescription: dict[str, Any],
        symptoms: str | None = None,
    ) -> dict[str, Any]:
        """Mark a booking COMPLETED and attach its prescription."""
        key = booking_id.strip().upper()
        with self._lock:
            booking = self._bookings.get(key)
            if booking is None:
                return {
                    "ok": False,
                    "error": "booking_not_found",
                    "message": f"Booking '{booking_id}' was not found.",
                }
            booking["status"] = "COMPLETED"
            booking["prescription"] = copy.deepcopy(prescription)
            if symptoms is not None:
                booking["symptoms"] = symptoms
            booking["completed_at"] = datetime.now(timezone.utc).isoformat()
            return {
                "ok": True,
                "status": "COMPLETED",
                "booking_id": booking["booking_id"],
                "booking": copy.deepcopy(booking),
            }

    @staticmethod
    def _slot_capacity(slot: dict[str, Any], provider: dict[str, Any], ptype: str) -> int:
        if "capacity" in slot and isinstance(slot["capacity"], int) and slot["capacity"] >= 1:
            return slot["capacity"]
        if "slot_capacity" in provider and isinstance(provider["slot_capacity"], int) and provider["slot_capacity"] >= 1:
            return provider["slot_capacity"]
        return DEFAULT_RADIOLOGY_SLOT_CAPACITY if ptype == "radiology" else DEFAULT_DOCTOR_SLOT_CAPACITY

    @classmethod
    def _slot_booked_count(cls, slot: dict[str, Any], provider: dict[str, Any], ptype: str) -> int:
        cap = cls._slot_capacity(slot, provider, ptype)
        if isinstance(slot.get("booked_count"), int):
            return max(0, slot["booked_count"])
        if isinstance(slot.get("bookings"), list):
            return len(slot["bookings"])
        return cap if slot.get("booked") else 0

    @staticmethod
    def _build_queue_heads_up(time_str: str, queue_position: int, capacity: int) -> str:
        patients_ahead = max(0, queue_position - 1)
        if capacity <= 1:
            return f"Dedicated {time_str} slot reserved for you."
        if patients_ahead == 0:
            return f"You are 1st in the {time_str} queue (10-15 min per patient)."
        if patients_ahead == 1:
            return f"1 patient is ahead of you in the {time_str} queue (10-15 min per patient)."
        return f"{patients_ahead} patients are ahead of you in the {time_str} queue (10-15 min per patient)."

    def _summarize_unlocked(
        self, provider: dict[str, Any], ptype: str, date: str
    ) -> dict[str, Any]:
        leave_reason = provider.get("unavailable_dates", {}).get(date)
        if leave_reason is not None:
            date_info = get_date_info(date)
            empty_buckets: dict[str, dict[str, Any]] = {
                b: {
                    "open": [],
                    "booked": [],
                    "slots": [],
                    "total": 0,
                    "booked_count": 0,
                    "capacity": 0,
                    "remaining_spots": 0,
                    "is_full": True,
                    "on_leave": True,
                    "leave_reason": leave_reason,
                }
                for b in BUCKET_ORDER
            }
            return {
                "ok": True,
                "status": "ON_LEAVE",
                "on_leave": True,
                "reason": leave_reason,
                "provider_id": provider["id"],
                "provider_name": provider["name"],
                "provider_type": ptype,
                "department": provider["department"],
                "fee_inr": provider["fee_inr"],
                "room": provider.get("room"),
                "prep_note": provider.get("prep_note"),
                "date": date,
                "weekday": date_info["weekday"],
                "weekday_mr": date_info["weekday_mr"],
                "weekday_hi": date_info["weekday_hi"],
                "buckets": empty_buckets,
                "open_slots": [],
                "booked_slots": [],
                "all_open_slots": [],
                "total_open": 0,
                "full_buckets": list(BUCKET_ORDER),
                "open_buckets": [],
                "any_open": False,
            }

        day_slots = self._ensure_date_slots(provider, ptype, date) or []
        buckets: dict[str, dict[str, Any]] = {
            b: {
                "open": [],
                "booked": [],
                "slots": [],
                "total": 0,
                "booked_count": 0,
                "capacity": 0,
                "remaining_spots": 0,
                "is_full": True,
            }
            for b in BUCKET_ORDER
        }
        all_open_slots: list[dict[str, Any]] = []

        for slot in day_slots:
            t = normalize_time(slot["time"])
            b = classify_bucket(t, slot.get("bucket"))
            cap = self._slot_capacity(slot, provider, ptype)
            b_count = self._slot_booked_count(slot, provider, ptype)
            remaining = max(0, cap - b_count)
            is_slot_full = bool(slot.get("booked")) or b_count >= cap

            slot_live_bookings = [
                {
                    "booking_id": b["booking_id"],
                    "patient_name": b.get("patient_name", ""),
                    "age": b.get("age"),
                    "location": b.get("location"),
                    "mobile_masked": _mask_phone(b.get("phone")),
                    "phone": b.get("phone"),
                    "symptoms": b.get("symptoms") or "",
                    "queue_position": b.get("queue_position") or 1,
                    "status": b.get("status", "CONFIRMED"),
                    "prescription": copy.deepcopy(b.get("prescription")),
                }
                for b in self._bookings.values()
                if b.get("provider_id") == provider["id"]
                and b.get("date") == date
                and normalize_time(b.get("time", "")) == t
            ]
            slot_live_bookings.sort(key=lambda item: item["queue_position"])

            buckets[b]["total"] += 1
            buckets[b]["booked_count"] += b_count
            buckets[b]["capacity"] += cap
            buckets[b]["remaining_spots"] += remaining
            buckets[b]["slots"].append(
                {
                    "time": t,
                    "booked_count": b_count,
                    "capacity": cap,
                    "remaining_spots": remaining,
                    "is_full": is_slot_full,
                    "bookings": slot_live_bookings,
                }
            )

            if is_slot_full:
                buckets[b]["booked"].append(t)
            else:
                buckets[b]["open"].append(t)
                all_open_slots.append(
                    {
                        "time": t,
                        "bucket": b,
                        "booked_count": b_count,
                        "capacity": cap,
                        "remaining_spots": remaining,
                    }
                )

        open_slots: dict[str, list[str]] = {}
        booked_slots: dict[str, list[str]] = {}
        full_buckets: list[str] = []
        open_buckets: list[str] = []

        for b in BUCKET_ORDER:
            buckets[b]["open"].sort()
            buckets[b]["booked"].sort()
            buckets[b]["is_full"] = len(buckets[b]["open"]) == 0
            open_slots[b] = list(buckets[b]["open"])
            booked_slots[b] = list(buckets[b]["booked"])
            if buckets[b]["is_full"]:
                full_buckets.append(b)
            else:
                open_buckets.append(b)

        all_open_slots.sort(key=lambda s: s["time"])
        date_info = get_date_info(date)

        return {
            "ok": True,
            "provider_id": provider["id"],
            "provider_name": provider["name"],
            "provider_type": ptype,
            "department": provider["department"],
            "fee_inr": provider["fee_inr"],
            "room": provider.get("room"),
            "prep_note": provider.get("prep_note"),
            "date": date,
            "weekday": date_info["weekday"],
            "weekday_mr": date_info["weekday_mr"],
            "weekday_hi": date_info["weekday_hi"],
            "buckets": buckets,
            "open_slots": open_slots,
            "booked_slots": booked_slots,
            "all_open_slots": all_open_slots,
            "total_open": len(all_open_slots),
            "full_buckets": full_buckets,
            "open_buckets": open_buckets,
            "any_open": len(all_open_slots) > 0,
        }

    def summarize_day_buckets(self, provider_id: str, date: str) -> dict[str, Any]:
        """Group slots for provider_id on date into morning/noon/evening buckets."""
        with self._lock:
            provider, ptype = self._find_provider(provider_id)
            if provider is None or ptype is None:
                return {
                    "ok": False,
                    "error": "provider_not_found",
                    "message": f"Provider '{provider_id}' was not found.",
                }
            return self._summarize_unlocked(provider, ptype, date)

    def get_provider_day_schedule(self, provider_id: str, date: str) -> dict[str, Any]:
        """Return full day schedule with slot-level patient bookings for the Hospital Desk drawer."""
        with self._lock:
            provider, ptype = self._find_provider(provider_id)
            if provider is None or ptype is None:
                return {
                    "ok": False,
                    "error": "provider_not_found",
                    "message": f"Provider '{provider_id}' was not found.",
                }
            summary = self._summarize_unlocked(provider, ptype, date)
            summary["unavailable_dates"] = copy.deepcopy(provider.get("unavailable_dates", {}))
            summary["radiologist"] = provider.get("radiologist")
            summary["available_dates"] = get_rolling_week_dates()
            return summary

    def _find_next_available_date(
        self, provider: dict[str, Any], ptype: str, after_date: str
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Find the earliest date strictly after after_date that has at least one open slot."""
        leave_dates = set(provider.get("unavailable_dates", {}).keys())
        candidate_set = (set(provider.get("slots", {}).keys()) | set(get_rolling_week_dates())) - leave_dates
        available_dates = sorted(d for d in candidate_set if d > after_date)
        # Prefer exact next calendar day first if present, then chronological order.
        try:
            next_day = (dt_date.fromisoformat(after_date) + timedelta(days=1)).isoformat()
            if next_day in available_dates:
                available_dates.remove(next_day)
                available_dates.insert(0, next_day)
        except ValueError:
            pass

        for candidate_date in available_dates:
            summary = self._summarize_unlocked(provider, ptype, candidate_date)
            if summary["any_open"]:
                return candidate_date, summary
        return None, None

    def negotiate_slot(
        self,
        provider_id: str,
        date: str,
        preferred_window: str | None = None,
    ) -> dict[str, Any]:
        """Negotiate same-day buckets first; spill over to the next day only when all 3 buckets are full."""
        with self._lock:
            provider, ptype = self._find_provider(provider_id)
            if provider is None or ptype is None:
                return {
                    "ok": False,
                    "error": "provider_not_found",
                    "message": f"Provider '{provider_id}' was not found.",
                }

            pref = normalize_window(preferred_window)
            summary = self._summarize_unlocked(provider, ptype, date)

            if summary["any_open"]:
                # Rule 2: Negotiate on the requested day first.
                if pref and summary["open_slots"][pref]:
                    chosen_bucket = pref
                    chosen_time = summary["open_slots"][pref][0]
                    matched_pref = True
                    reason = "preferred_window_available"
                else:
                    chosen_bucket = summary["open_buckets"][0]
                    chosen_time = summary["open_slots"][chosen_bucket][0]
                    matched_pref = pref is None
                    reason = (
                        "preferred_window_full_same_day_alternative"
                        if pref is not None
                        else "same_day_bucket_negotiation"
                    )

                req_info = get_date_info(date)
                slot_meta = next(
                    (s for s in summary["buckets"][chosen_bucket]["slots"] if s["time"] == chosen_time),
                    {"booked_count": 0, "capacity": 1, "remaining_spots": 1},
                )
                next_pos = slot_meta["booked_count"] + 1
                return {
                    "ok": True,
                    "available": True,
                    "provider_id": provider["id"],
                    "provider_name": provider["name"],
                    "provider_type": ptype,
                    "department": provider["department"],
                    "fee_inr": provider["fee_inr"],
                    "room": provider.get("room"),
                    "prep_note": provider.get("prep_note"),
                    "requested_date": date,
                    "requested_weekday": req_info["weekday"],
                    "preferred_window": pref,
                    "offered_date": date,
                    "offered_weekday": req_info["weekday"],
                    "offered_weekday_mr": req_info["weekday_mr"],
                    "offered_weekday_hi": req_info["weekday_hi"],
                    "offered_time": chosen_time,
                    "offered_bucket": chosen_bucket,
                    "offered_slot": {
                        "date": date,
                        "time": chosen_time,
                        "bucket": chosen_bucket,
                    },
                    "capacity": slot_meta["capacity"],
                    "booked_count": slot_meta["booked_count"],
                    "remaining_spots": slot_meta["remaining_spots"],
                    "next_queue_position": next_pos,
                    "patients_ahead": max(0, next_pos - 1),
                    "queue_heads_up": self._build_queue_heads_up(chosen_time, next_pos, slot_meta["capacity"]),
                    "full_buckets": summary["full_buckets"],
                    "open_buckets": summary["open_buckets"],
                    "open_slots": summary["open_slots"],
                    "booked_slots": summary["booked_slots"],
                    "matched_preferred_window": matched_pref,
                    "spillover_next_day": False,
                    "needs_user_confirmation": True,
                    "reason": reason,
                }

            # All three buckets on the requested date are full -> check next day spillover.
            next_date, next_summary = self._find_next_available_date(provider, ptype, date)
            if next_date is not None and next_summary is not None:
                if pref and next_summary["open_slots"][pref]:
                    chosen_bucket = pref
                    chosen_time = next_summary["open_slots"][pref][0]
                else:
                    chosen_bucket = next_summary["open_buckets"][0]
                    chosen_time = next_summary["open_slots"][chosen_bucket][0]

                req_info = get_date_info(date)
                next_info = get_date_info(next_date)
                return {
                    "ok": True,
                    "available": True,
                    "provider_id": provider["id"],
                    "provider_name": provider["name"],
                    "provider_type": ptype,
                    "department": provider["department"],
                    "fee_inr": provider["fee_inr"],
                    "room": provider.get("room"),
                    "prep_note": provider.get("prep_note"),
                    "requested_date": date,
                    "requested_weekday": req_info["weekday"],
                    "preferred_window": pref,
                    "offered_date": next_date,
                    "offered_weekday": next_info["weekday"],
                    "offered_weekday_mr": next_info["weekday_mr"],
                    "offered_weekday_hi": next_info["weekday_hi"],
                    "offered_time": chosen_time,
                    "offered_bucket": chosen_bucket,
                    "offered_slot": {
                        "date": next_date,
                        "time": chosen_time,
                        "bucket": chosen_bucket,
                    },
                    "full_buckets": summary["full_buckets"],
                    "open_buckets": next_summary["open_buckets"],
                    "open_slots": next_summary["open_slots"],
                    "booked_slots": next_summary["booked_slots"],
                    "matched_preferred_window": False,
                    "on_leave": summary.get("on_leave", False),
                    "leave_reason": summary.get("reason") if summary.get("on_leave") else None,
                    "spillover_next_day": True,
                    "needs_user_confirmation": True,
                    "reason": (
                        "provider_on_leave_spillover_next_working_day"
                        if summary.get("on_leave")
                        else "requested_day_full_spillover_next_day"
                    ),
                }

            return {
                "ok": True,
                "available": False,
                "provider_id": provider["id"],
                "provider_name": provider["name"],
                "provider_type": ptype,
                "department": provider["department"],
                "requested_date": date,
                "preferred_window": pref,
                "offered_date": None,
                "offered_time": None,
                "offered_bucket": None,
                "offered_slot": None,
                "full_buckets": summary["full_buckets"],
                "open_buckets": [],
                "open_slots": {b: [] for b in BUCKET_ORDER},
                "matched_preferred_window": False,
                "spillover_next_day": False,
                "needs_user_confirmation": False,
                "reason": "no_slots_available",
            }

    def recommend_by_symptoms(
        self,
        symptoms_text: str,
        preferred_date: str | None = None,
    ) -> dict[str, Any]:
        """Match multilingual symptom phrases against doctors & radiology and return ranked candidates with bucket status."""
        if not isinstance(symptoms_text, str) or not symptoms_text.strip():
            return {
                "ok": False,
                "error": "empty_symptoms",
                "message": "Please share the patient's symptoms so I can recommend the right doctor or scan.",
            }

        with self._lock:
            target_date = preferred_date.strip() if isinstance(preferred_date, str) and preferred_date.strip() else self.demo_today
            expanded_text = _expand_symptom_text(symptoms_text)
            query_tokens = _extract_tokens(expanded_text)
            informative_query_tokens = query_tokens - _GENERIC_SYMPTOM_TOKENS
            explicit_radiology_intent = bool(query_tokens & _RADIOLOGY_INTENT_TERMS)
            emergency_flag = any(pat in expanded_text for pat in _EMERGENCY_PATTERNS)
            unavailable_specialty = next(
                (spec for spec in _UNAVAILABLE_DOCTOR_SPECIALTIES if _phrase_in_text(spec, expanded_text)),
                None,
            )

            scored_candidates: list[dict[str, Any]] = []

            for category, ptype in (("doctors", "doctor"), ("radiology", "radiology")):
                if unavailable_specialty and not explicit_radiology_intent and ptype == "radiology":
                    continue
                for idx, provider in enumerate(self._data.get(category, [])):
                    score = 0.0
                    matched_terms: list[str] = []
                    matched_phrases_lower: set[str] = set()

                    # 0. Devanagari / explicit provider name match
                    for alias_text, mapped_id in _PROVIDER_DEVANAGARI_ALIASES.items():
                        if mapped_id == provider["id"] and alias_text in symptoms_text:
                            score += 12.0
                            if alias_text not in matched_terms:
                                matched_terms.append(alias_text)

                    name_l = provider["name"].lower()
                    if name_l in expanded_text:
                        score += 12.0
                        matched_terms.append(provider["name"])

                    # 1. Exact phrase matches against symptom_tags (higher weight for multi-word specificity)
                    for tag in provider.get("symptom_tags", []):
                        tag_l = tag.lower().strip()
                        if _phrase_in_text(tag_l, expanded_text):
                            word_count = len(tag_l.split())
                            score += 10.0 + 4.0 * word_count
                            matched_phrases_lower.add(tag_l)
                            if tag not in matched_terms:
                                matched_terms.append(tag)

                    # 2. Exact phrase matches against aliases (avoid double-counting tags)
                    for alias in provider.get("aliases", []):
                        alias_l = alias.lower().strip()
                        if alias_l in matched_phrases_lower:
                            continue
                        if _phrase_in_text(alias_l, expanded_text):
                            word_count = len(alias_l.split())
                            score += 6.0 + 2.0 * word_count
                            matched_phrases_lower.add(alias_l)
                            if alias not in matched_terms:
                                matched_terms.append(alias)

                    # 3. Informative token overlap against tags/aliases/department
                    provider_phrases = (
                        provider.get("symptom_tags", [])
                        + provider.get("aliases", [])
                        + [provider.get("department", "")]
                    )
                    provider_tokens: set[str] = set()
                    for phrase in provider_phrases:
                        provider_tokens |= _extract_tokens(phrase)

                    informative_overlap = informative_query_tokens & (
                        provider_tokens - _GENERIC_SYMPTOM_TOKENS
                    )
                    if informative_overlap:
                        score += 2.5 * len(informative_overlap)
                        for tok in sorted(informative_overlap):
                            if tok not in matched_terms:
                                matched_terms.append(tok)

                    if score > 0:
                        day_buckets = self._summarize_unlocked(provider, ptype, target_date)
                        negotiation = self.negotiate_slot(provider["id"], target_date)
                        scored_candidates.append(
                            {
                                "provider_id": provider["id"],
                                "provider_name": provider["name"],
                                "provider_type": ptype,
                                "department": provider["department"],
                                "fee_inr": provider["fee_inr"],
                                "room": provider.get("room"),
                                "prep_note": provider.get("prep_note"),
                                "score": round(score, 2),
                                "matched_terms": matched_terms,
                                "day_buckets": day_buckets,
                                "negotiation": negotiation,
                                "next_available_slot": negotiation.get("offered_slot"),
                                "spillover_next_day": negotiation.get("spillover_next_day", False),
                                "_sort_order": idx,
                            }
                        )

            fallback_used = False
            if not scored_candidates:
                # Safe front-desk fallback: General Medicine
                fallback_used = True
                gen_doc, ptype = self._find_provider("doc_gen_01")
                if gen_doc is not None and ptype is not None:
                    day_buckets = self._summarize_unlocked(gen_doc, ptype, target_date)
                    negotiation = self.negotiate_slot(gen_doc["id"], target_date)
                    scored_candidates.append(
                        {
                            "provider_id": gen_doc["id"],
                            "provider_name": gen_doc["name"],
                            "provider_type": ptype,
                            "department": gen_doc["department"],
                            "fee_inr": gen_doc["fee_inr"],
                            "room": gen_doc.get("room"),
                            "prep_note": gen_doc.get("prep_note"),
                            "score": 0.0,
                            "matched_terms": [],
                            "day_buckets": day_buckets,
                            "negotiation": negotiation,
                            "next_available_slot": negotiation.get("offered_slot"),
                            "spillover_next_day": negotiation.get("spillover_next_day", False),
                            "_sort_order": 0,
                        }
                    )

            def _rank_key(item: dict[str, Any]) -> tuple[Any, ...]:
                type_priority = (
                    (0 if item["provider_type"] == "radiology" else 1)
                    if explicit_radiology_intent
                    else (0 if item["provider_type"] == "doctor" else 1)
                )
                return (
                    -item["score"],
                    type_priority,
                    0 if item["day_buckets"]["any_open"] else 1,
                    0 if item["negotiation"].get("available") else 1,
                    item["_sort_order"],
                )

            scored_candidates.sort(key=_rank_key)
            for item in scored_candidates:
                item.pop("_sort_order", None)

            date_info = get_date_info(target_date)
            specialist_available = unavailable_specialty is None
            return {
                "ok": True,
                "symptoms_text": symptoms_text,
                "preferred_date": target_date,
                "preferred_date_info": date_info,
                "emergency_flag": emergency_flag,
                "specialist_available": specialist_available,
                "unavailable_specialty": unavailable_specialty,
                "fallback_used": fallback_used,
                "top_recommendation": scored_candidates[0] if scored_candidates else None,
                "recommendations": scored_candidates,
            }

    def _generate_booking_id(self) -> str:
        """Generate a unique GV-2026-XXXX booking identifier."""
        while True:
            self._booking_counter += 1
            suffix = secrets.token_hex(2).upper()
            booking_id = f"GV-2026-{suffix}"
            if booking_id not in self._bookings:
                return booking_id

    def book_slot(
        self,
        provider_id: str,
        date: str,
        time: str,
        patient_name: str,
        age: int | None = None,
        location: str | None = None,
        phone: str | None = None,
    ) -> dict[str, Any]:
        """Validate patient intake, atomically book an open slot, and reject double-booking gracefully."""
        intake = validate_intake(
            patient_name=patient_name,
            age=age,
            location=location,
            phone=phone,
        )
        if not intake["valid"]:
            return {
                "ok": False,
                "error": "invalid_intake",
                "missing_fields": intake["missing_fields"],
                "field_errors": intake["errors"],
                "message": intake["message"],
            }

        clean_name = intake["normalized"]["patient_name"]
        clean_age = intake["normalized"]["age"]
        clean_location = intake["normalized"]["location"]
        clean_phone = intake["normalized"]["phone"]
        norm_time = normalize_time(time)

        with self._lock:
            provider, ptype = self._find_provider(provider_id)
            if provider is None or ptype is None:
                return {
                    "ok": False,
                    "error": "provider_not_found",
                    "message": f"Provider '{provider_id}' was not found.",
                }

            leave_reason = provider.get("unavailable_dates", {}).get(date)
            if leave_reason is not None:
                next_date, _ = self._find_next_available_date(provider, ptype, date)
                return {
                    "ok": False,
                    "status": "PROVIDER_ON_LEAVE",
                    "error": "provider_on_leave",
                    "reason": leave_reason,
                    "message": f"{provider['name']} is on leave on {date} ({leave_reason}).",
                    "provider_id": provider["id"],
                    "provider_name": provider["name"],
                    "date": date,
                    "next_available_date": next_date,
                }

            day_slots = self._ensure_date_slots(provider, ptype, date)
            if day_slots is None:
                return {
                    "ok": False,
                    "error": "date_not_found",
                    "message": f"No schedule found for {provider['name']} on {date}.",
                    "provider_id": provider["id"],
                    "date": date,
                }

            target_slot: dict[str, Any] | None = None
            for slot in day_slots:
                if normalize_time(slot["time"]) == norm_time:
                    target_slot = slot
                    break

            if target_slot is None:
                return {
                    "ok": False,
                    "error": "slot_not_found",
                    "message": f"Slot {norm_time} does not exist for {provider['name']} on {date}.",
                    "provider_id": provider["id"],
                    "date": date,
                    "time": norm_time,
                }

            cap = self._slot_capacity(target_slot, provider, ptype)
            b_count = self._slot_booked_count(target_slot, provider, ptype)
            if target_slot.get("booked") or b_count >= cap:
                return {
                    "ok": False,
                    "error": "slot_already_booked",
                    "message": f"Slot {norm_time} on {date} for {provider['name']} is already booked.",
                    "provider_id": provider["id"],
                    "provider_name": provider["name"],
                    "date": date,
                    "time": norm_time,
                    "capacity": cap,
                    "booked_count": b_count,
                }

            booking_id = self._generate_booking_id()
            bucket = classify_bucket(norm_time, target_slot.get("bucket"))
            new_booked_count = b_count + 1
            queue_position = new_booked_count
            patients_ahead = queue_position - 1
            remaining_spots = max(0, cap - new_booked_count)
            queue_heads_up = self._build_queue_heads_up(norm_time, queue_position, cap)

            bookings_list = target_slot.setdefault("bookings", [])
            bookings_list.append(
                {
                    "booking_id": booking_id,
                    "patient_name": clean_name,
                    "queue_position": queue_position,
                }
            )
            target_slot["booked_count"] = new_booked_count
            target_slot["booked"] = new_booked_count >= cap
            target_slot["patient"] = clean_name
            target_slot["booking_id"] = booking_id

            qr_core = {
                "booking_id": booking_id,
                "provider_id": provider["id"],
                "date": date,
                "time": norm_time,
                "dept": provider["department"],
            }
            qr_payload = {
                **qr_core,
                "sig": self._sign_qr_payload(qr_core),
            }

            booking: dict[str, Any] = {
                "ok": True,
                "status": "CONFIRMED",
                "booking_id": booking_id,
                "hospital": self.hospital_name,
                "provider_id": provider["id"],
                "provider_name": provider["name"],
                "provider_type": ptype,
                "department": provider["department"],
                "date": date,
                "time": norm_time,
                "bucket": bucket,
                "fee_inr": provider["fee_inr"],
                "room": provider.get("room"),
                "prep_note": provider.get("prep_note"),
                "patient_name": clean_name,
                "age": clean_age,
                "location": clean_location,
                "phone": clean_phone,
                "capacity": cap,
                "booked_count": new_booked_count,
                "queue_position": queue_position,
                "patients_ahead": patients_ahead,
                "remaining_spots": remaining_spots,
                "queue_heads_up": queue_heads_up,
                "qr_payload": qr_payload,
                "arrived_at": None,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self._bookings[booking_id] = copy.deepcopy(booking)
            return booking


# Default singleton scheduler instance & module-level convenience API
scheduler = Scheduler()


def reset_scheduler() -> None:
    scheduler.reset()


def get_provider(provider_id: str) -> dict[str, Any] | None:
    return scheduler.get_provider(provider_id)


def list_providers() -> dict[str, Any]:
    return scheduler.list_providers()


def get_booking(booking_id: str) -> dict[str, Any] | None:
    return scheduler.get_booking(booking_id)


def list_bookings() -> list[dict[str, Any]]:
    return scheduler.list_bookings()


def checkin_booking(booking_id: str) -> dict[str, Any]:
    return scheduler.checkin_booking(booking_id)


def summarize_day_buckets(provider_id: str, date: str) -> dict[str, Any]:
    return scheduler.summarize_day_buckets(provider_id, date)


def get_provider_day_schedule(provider_id: str, date: str) -> dict[str, Any]:
    return scheduler.get_provider_day_schedule(provider_id, date)


def negotiate_slot(
    provider_id: str,
    date: str,
    preferred_window: str | None = None,
) -> dict[str, Any]:
    return scheduler.negotiate_slot(
        provider_id=provider_id,
        date=date,
        preferred_window=preferred_window,
    )


def recommend_by_symptoms(
    symptoms_text: str,
    preferred_date: str | None = None,
) -> dict[str, Any]:
    return scheduler.recommend_by_symptoms(
        symptoms_text=symptoms_text,
        preferred_date=preferred_date,
    )


def book_slot(
    provider_id: str,
    date: str,
    time: str,
    patient_name: str,
    age: int | None = None,
    location: str | None = None,
    phone: str | None = None,
) -> dict[str, Any]:
    return scheduler.book_slot(
        provider_id=provider_id,
        date=date,
        time=time,
        patient_name=patient_name,
        age=age,
        location=location,
        phone=phone,
    )


def complete_booking(
    booking_id: str,
    prescription: dict[str, Any],
    symptoms: str | None = None,
) -> dict[str, Any]:
    return scheduler.complete_booking(
        booking_id=booking_id,
        prescription=prescription,
        symptoms=symptoms,
    )
