"""Tests for multilingual symptom triage and strict patient intake validation."""

import pytest

from app.scheduler import (
    book_slot,
    recommend_by_symptoms,
    reset_scheduler,
    summarize_day_buckets,
    validate_intake,
)


@pytest.fixture(autouse=True)
def _reset_state():
    reset_scheduler()
    yield
    reset_scheduler()


def test_minglish_pet_dukhte_matches_general_medicine_and_usg():
    result = recommend_by_symptoms("Mala sakalpasun pet dukhte", "2026-12-19")
    assert result["ok"] is True
    assert result["fallback_used"] is False
    assert len(result["recommendations"]) >= 2

    provider_ids = [r["provider_id"] for r in result["recommendations"]]
    assert "doc_gen_01" in provider_ids
    assert "rad_usg_01" in provider_ids

    # General Medicine should be top recommendation for general stomach pain
    top = result["top_recommendation"]
    assert top["provider_id"] == "doc_gen_01"
    assert top["department"] == "General Medicine"
    assert top["day_buckets"]["ok"] is True
    assert top["day_buckets"]["any_open"] is True
    assert top["next_available_slot"] is not None

    # USG candidate also carries its day_buckets status
    usg = next(r for r in result["recommendations"] if r["provider_id"] == "rad_usg_01")
    assert usg["department"] == "Radiology - Ultrasound"
    assert usg["day_buckets"]["any_open"] is True


def test_chhati_dukhte_matches_cardiology_kulkarni_with_noon_slot():
    result = recommend_by_symptoms("chhati dukhte", "2026-12-19")
    assert result["ok"] is True
    assert result["fallback_used"] is False

    top = result["top_recommendation"]
    assert top is not None
    assert top["provider_id"] == "doc_cardio_01"
    assert top["provider_name"] == "Dr. Rohan Kulkarni"
    assert top["department"] == "Cardiology"
    assert top["day_buckets"]["full_buckets"] == ["morning", "evening"]
    assert top["day_buckets"]["open_slots"]["noon"] == ["12:30"]
    assert top["day_buckets"]["any_open"] is True
    assert top["next_available_slot"] == {
        "date": "2026-12-19",
        "time": "12:30",
        "bucket": "noon",
    }
    assert top["spillover_next_day"] is False


def test_multilingual_hinglish_marathi_and_spillover_triage():
    # Hinglish child fever -> Pediatrics
    pedia = recommend_by_symptoms("Mere bacche ko bukhar hai", "2026-12-19")
    assert pedia["ok"] is True
    assert pedia["top_recommendation"]["provider_id"] == "doc_pedia_01"
    assert pedia["top_recommendation"]["department"] == "Pediatrics"

    # Devanagari Marathi -> Cardiology
    mr_cardio = recommend_by_symptoms("छाती दुखते", "2026-12-19")
    assert mr_cardio["ok"] is True
    assert mr_cardio["top_recommendation"]["provider_id"] == "doc_cardio_01"

    # MRI symptom on full day -> recommends MRI 3T with earliest spillover to 2026-12-20
    mri = recommend_by_symptoms("slipped disc spine issue", "2026-12-19")
    assert mri["ok"] is True
    assert mri["top_recommendation"]["provider_id"] == "rad_mri_01"
    assert mri["top_recommendation"]["day_buckets"]["any_open"] is False
    assert mri["top_recommendation"]["spillover_next_day"] is True
    assert mri["top_recommendation"]["next_available_slot"]["date"] == "2026-12-20"
    assert mri["top_recommendation"]["next_available_slot"]["time"] == "08:30"


def test_validate_intake_rejects_invalid_phone_and_missing_age():
    res = validate_intake(
        patient_name="Snehal Patil",
        age=None,
        location="Kothrud, Pune",
        phone="12345",
    )
    assert res["valid"] is False
    assert "age" in res["missing_fields"]
    assert "phone" in res["missing_fields"]
    assert "patient_name" not in res["missing_fields"]
    assert "location" not in res["missing_fields"]
    assert "age" in res["message"].lower()
    assert "10-digit" in res["message"].lower()

    # Out-of-range age and boolean age must also be rejected
    bad_age = validate_intake("Snehal Patil", 150, "Kothrud", "9876543210")
    assert bad_age["valid"] is False
    assert bad_age["missing_fields"] == ["age"]

    bool_age = validate_intake("Snehal Patil", True, "Kothrud", "9876543210")
    assert bool_age["valid"] is False
    assert bool_age["missing_fields"] == ["age"]


def test_validate_intake_normalizes_indian_mobile_numbers():
    res = validate_intake(
        patient_name="  Rohan   Joshi  ",
        age="34",
        location="  Baner, Pune ",
        phone="+91 98765-43210",
    )
    assert res["valid"] is True
    assert res["missing_fields"] == []
    assert res["normalized"] == {
        "patient_name": "Rohan Joshi",
        "age": 34,
        "location": "Baner, Pune",
        "phone": "9876543210",
    }

    # Leading 0 format also normalizes cleanly
    res_zero = validate_intake("Rohan Joshi", 34, "Baner", "098765-43210")
    assert res_zero["valid"] is True
    assert res_zero["normalized"]["phone"] == "9876543210"


def test_book_slot_enforces_intake_validation_and_normalizes_phone():
    # Missing age & invalid phone must reject without mutating the slot
    failed = book_slot(
        provider_id="doc_cardio_01",
        date="2026-12-19",
        time="12:30",
        patient_name="Aarav Deshpande",
        age=None,
        location="Kothrud, Pune",
        phone="98765",
    )
    assert failed["ok"] is False
    assert failed["error"] == "invalid_intake"
    assert set(failed["missing_fields"]) == {"age", "phone"}

    # Slot must still be open after failed intake validation
    summary = summarize_day_buckets("doc_cardio_01", "2026-12-19")
    assert summary["open_slots"]["noon"] == ["12:30"]

    # Booking with +91 98765-43210 succeeds and stores normalized 10-digit phone
    booked = book_slot(
        provider_id="doc_cardio_01",
        date="2026-12-19",
        time="12:30",
        patient_name="Aarav Deshpande",
        age=42,
        location="Kothrud, Pune",
        phone="+91 98765-43210",
    )
    assert booked["ok"] is True
    assert booked["status"] == "CONFIRMED"
    assert booked["phone"] == "9876543210"

