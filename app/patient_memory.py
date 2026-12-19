"""Per-user appointment & prescription memory backed by Firestore with data/user_history.json fallback."""

from __future__ import annotations

import copy
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import app.config as app_config
from app.firebase_auth import get_firebase_app

_MEMORY_LOCK = threading.RLock()


def _get_firestore_client() -> Any | None:
    """Return a lazy-initialized Firestore client when ENABLE_FIREBASE=true and available."""
    if not app_config.ENABLE_FIREBASE:
        return None
    try:
        from firebase_admin import firestore  # type: ignore[import-not-found]
    except ImportError:
        return None
    fb_app = get_firebase_app()
    if fb_app is None:
        return None
    try:
        return firestore.client(app=fb_app)
    except Exception:
        return None


def _default_seeded_visits() -> list[dict[str, Any]]:
    """Return 2 realistic COMPLETED visits for demo/first-login patient memory."""
    return [
        {
            "booking_id": "GV-2026-1018",
            "provider_id": "doc_gen_01",
            "doctor_name": "Dr. Meera Joshi",
            "department": "General Medicine",
            "date": "2026-10-18",
            "time": "11:00",
            "status": "COMPLETED",
            "symptoms": "High fever, body ache, and mild cold for 2 days",
            "prescription": {
                "diagnosis": "Acute Viral Fever",
                "medicines": [
                    {
                        "name": "Dolo 650 (Paracetamol)",
                        "dosage": "1 tablet every 8 hours after food if fever > 100°F",
                        "duration": "3 days",
                    },
                    {
                        "name": "Montair LC",
                        "dosage": "1 tablet at bedtime",
                        "duration": "5 days",
                    },
                ],
                "advice": "Drink warm fluids, take steam inhalation twice daily, and rest for 3 days.",
                "follow_up_date": "2026-10-25",
            },
        },
        {
            "booking_id": "GV-2026-1112",
            "provider_id": "doc_ortho_01",
            "doctor_name": "Dr. Sneha Deshmukh",
            "department": "Orthopedics",
            "date": "2026-11-12",
            "time": "13:00",
            "status": "COMPLETED",
            "symptoms": "Right knee pain while climbing stairs",
            "prescription": {
                "diagnosis": "Mild Patellofemoral Strain",
                "medicines": [
                    {
                        "name": "Zerodol-P",
                        "dosage": "1 tablet twice daily after meals",
                        "duration": "5 days",
                    },
                    {
                        "name": "Volini Gel",
                        "dosage": "Apply gently on right knee twice daily",
                        "duration": "7 days",
                    },
                ],
                "advice": "Avoid deep squatting and excess stair climbing for 1 week; use warm compress at night.",
                "follow_up_date": "2026-11-26",
            },
        },
    ]


def _history_path() -> Path:
    return Path(app_config.USER_HISTORY_PATH)


def _load_local_store() -> dict[str, dict[str, dict[str, Any]]]:
    path = _history_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def _save_local_store(store: dict[str, dict[str, dict[str, Any]]]) -> None:
    path = _history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding="utf-8")


def _normalize_appointment_record(
    booking: dict[str, Any],
    symptoms: str = "",
    prescription: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "booking_id": str(booking.get("booking_id", "")),
        "provider_id": str(booking.get("provider_id", "")),
        "doctor_name": str(booking.get("doctor_name") or booking.get("provider_name") or ""),
        "department": str(booking.get("department", "")),
        "date": str(booking.get("date", "")),
        "time": str(booking.get("time", "")),
        "status": str(booking.get("status", "CONFIRMED")),
        "symptoms": symptoms if symptoms else str(booking.get("symptoms") or ""),
        "prescription": copy.deepcopy(prescription if prescription is not None else booking.get("prescription")),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _ensure_seeded_for_user(uid: str) -> list[dict[str, Any]]:
    """Return user records, auto-seeding 2 realistic COMPLETED visits if empty and DEMO_SEED_HISTORY=true."""
    if not uid:
        return []

    fs_client = _get_firestore_client()
    if fs_client is not None:
        try:
            col_ref = fs_client.collection("users").document(uid).collection("appointments")
            docs = list(col_ref.stream())
            if not docs and app_config.DEMO_SEED_HISTORY:
                for visit in _default_seeded_visits():
                    col_ref.document(visit["booking_id"]).set(visit)
                docs = list(col_ref.stream())
            records = [d.to_dict() for d in docs if d.to_dict()]
            records.sort(key=lambda r: (r.get("date", ""), r.get("time", "")), reverse=True)
            return records
        except Exception:
            pass

    with _MEMORY_LOCK:
        store = _load_local_store()
        user_map = store.get(uid)
        if not user_map:
            if app_config.DEMO_SEED_HISTORY:
                user_map = {
                    visit["booking_id"]: copy.deepcopy(visit)
                    for visit in _default_seeded_visits()
                }
                store[uid] = user_map
                _save_local_store(store)
            else:
                return []
        records = [copy.deepcopy(v) for v in user_map.values()]
        records.sort(key=lambda r: (r.get("date", ""), r.get("time", "")), reverse=True)
        return records


def get_patient_history(uid: str) -> list[dict[str, Any]]:
    """Fetch a user's full appointment + prescription history (newest first)."""
    return _ensure_seeded_for_user(uid)


def save_user_appointment(
    uid: str,
    booking: dict[str, Any],
    symptoms: str = "",
) -> dict[str, Any]:
    """Save or update a booking in per-user memory under users/{uid}/appointments/{booking_id}."""
    if not uid or not booking.get("booking_id"):
        return {}

    _ensure_seeded_for_user(uid)
    record = _normalize_appointment_record(booking, symptoms=symptoms)
    bid = record["booking_id"]

    fs_client = _get_firestore_client()
    if fs_client is not None:
        try:
            fs_client.collection("users").document(uid).collection("appointments").document(bid).set(
                record, merge=True
            )
            return record
        except Exception:
            pass

    with _MEMORY_LOCK:
        store = _load_local_store()
        user_map = store.setdefault(uid, {})
        existing = user_map.get(bid, {})
        if not record["symptoms"] and existing.get("symptoms"):
            record["symptoms"] = existing["symptoms"]
        if record["prescription"] is None and existing.get("prescription") is not None:
            record["prescription"] = copy.deepcopy(existing["prescription"])
        user_map[bid] = copy.deepcopy(record)
        _save_local_store(store)
        return record


def update_appointment_status(
    booking_id: str,
    status: str,
    uid: str | None = None,
) -> dict[str, Any] | None:
    """Sync a status change (e.g. CHECKED_IN) into per-user memory if present."""
    bid = booking_id.strip().upper()
    fs_client = _get_firestore_client()
    if fs_client is not None and uid:
        try:
            doc_ref = fs_client.collection("users").document(uid).collection("appointments").document(bid)
            snap = doc_ref.get()
            if snap.exists:
                doc_ref.set({"status": status, "updated_at": datetime.now(timezone.utc).isoformat()}, merge=True)
                data = snap.to_dict() or {}
                data["status"] = status
                return data
            return None
        except Exception:
            pass

    with _MEMORY_LOCK:
        store = _load_local_store()
        target_uids = [uid] if uid else list(store.keys())
        for u in target_uids:
            user_map = store.get(u, {})
            if bid in user_map:
                user_map[bid]["status"] = status
                user_map[bid]["updated_at"] = datetime.now(timezone.utc).isoformat()
                _save_local_store(store)
                return copy.deepcopy(user_map[bid])
    return None


def complete_visit_with_prescription(
    booking: dict[str, Any],
    prescription: dict[str, Any],
    uid: str | None = None,
    symptoms: str | None = None,
) -> dict[str, Any]:
    """Mark a visit COMPLETED and attach prescription in patient_memory."""
    bid = str(booking.get("booking_id", "")).strip().upper()
    target_uid = uid or booking.get("uid")

    completed_booking = copy.deepcopy(booking)
    completed_booking["status"] = "COMPLETED"
    completed_booking["prescription"] = copy.deepcopy(prescription)
    if symptoms is not None:
        completed_booking["symptoms"] = symptoms

    fs_client = _get_firestore_client()
    if fs_client is not None and target_uid:
        try:
            record = _normalize_appointment_record(
                completed_booking,
                symptoms=symptoms or "",
                prescription=prescription,
            )
            fs_client.collection("users").document(target_uid).collection("appointments").document(bid).set(
                record, merge=True
            )
            return record
        except Exception:
            pass

    with _MEMORY_LOCK:
        store = _load_local_store()
        if not target_uid:
            for candidate_uid, user_map in store.items():
                if bid in user_map:
                    target_uid = candidate_uid
                    break
        if not target_uid:
            target_uid = "demo_user_om"

        _ensure_seeded_for_user(target_uid)
        store = _load_local_store()
        user_map = store.setdefault(target_uid, {})
        existing_symptoms = user_map.get(bid, {}).get("symptoms", "")
        record = _normalize_appointment_record(
            completed_booking,
            symptoms=symptoms if symptoms is not None else existing_symptoms,
            prescription=prescription,
        )
        user_map[bid] = copy.deepcopy(record)
        _save_local_store(store)
        return record


def build_memory_context(uid: str | None) -> str:
    """Build a compact, grounded summary of past visits and prescriptions for Vaani's instructions."""
    if not uid:
        return ""
    history = get_patient_history(uid)
    if not history:
        return ""

    lines: list[str] = [
        "Use ONLY these stored records when the patient asks about their past visits or prescriptions. "
        "Never invent diagnoses or medicines not listed below:"
    ]
    for rec in history[:6]:
        base = (
            f"- [{rec.get('date')} {rec.get('time')}] {rec.get('doctor_name')} "
            f"({rec.get('department')}) | Status: {rec.get('status')} | ID: {rec.get('booking_id')}"
        )
        if rec.get("symptoms"):
            base += f" | Symptoms: {rec['symptoms']}"
        rx = rec.get("prescription")
        if isinstance(rx, dict):
            meds = ", ".join(
                f"{m.get('name')} ({m.get('dosage')}, {m.get('duration')})"
                for m in (rx.get("medicines") or [])
                if isinstance(m, dict)
            )
            base += f" | Diagnosis: {rx.get('diagnosis', '')}"
            if meds:
                base += f" | Medicines: {meds}"
            if rx.get("advice"):
                base += f" | Advice: {rx['advice']}"
            if rx.get("follow_up_date"):
                base += f" | Follow-up: {rx['follow_up_date']}"
        lines.append(base)
    return "\n".join(lines)


def clear_local_history() -> None:
    """Clear local JSON patient memory file (used by tests)."""
    with _MEMORY_LOCK:
        path = _history_path()
        if path.exists():
            path.unlink()

