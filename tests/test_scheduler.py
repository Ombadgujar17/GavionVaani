"""Tests for deterministic slot engine, bucket negotiation, spillover, and atomic booking."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from app.scheduler import (
    book_slot,
    classify_bucket,
    negotiate_slot,
    reset_scheduler,
    summarize_day_buckets,
)


@pytest.fixture(autouse=True)
def _reset_state():
    reset_scheduler()
    yield
    reset_scheduler()


def test_bucket_classification_boundaries():
    assert classify_bucket("09:30") == "morning"
    assert classify_bucket("11:59") == "morning"
    assert classify_bucket("12:00") == "noon"
    assert classify_bucket("12:30") == "noon"
    assert classify_bucket("14:30") == "noon"
    assert classify_bucket("15:30") == "evening"
    assert classify_bucket("17:30") == "evening"


def test_kulkarni_same_day_noon_negotiation():
    summary = summarize_day_buckets("doc_cardio_01", "2026-12-19")
    assert summary["ok"] is True
    assert summary["provider_name"] == "Dr. Rohan Kulkarni"
    assert summary["full_buckets"] == ["morning", "evening"]
    assert summary["open_buckets"] == ["noon"]
    assert summary["open_slots"]["morning"] == []
    assert summary["open_slots"]["noon"] == ["12:30"]
    assert summary["open_slots"]["evening"] == []
    assert summary["any_open"] is True

    # Requesting morning, evening, or no preference stays on 2026-12-19 and offers 12:30 noon
    for pref in ("morning", "evening", None):
        offer = negotiate_slot("doc_cardio_01", "2026-12-19", preferred_window=pref)
        assert offer["ok"] is True
        assert offer["available"] is True
        assert offer["full_buckets"] == ["morning", "evening"]
        assert offer["offered_date"] == "2026-12-19"
        assert offer["offered_time"] == "12:30"
        assert offer["offered_bucket"] == "noon"
        assert offer["spillover_next_day"] is False
        assert offer["needs_user_confirmation"] is True


def test_mri_full_day_spillover_to_next_day():
    summary = summarize_day_buckets("rad_mri_01", "2026-12-19")
    assert summary["ok"] is True
    assert summary["full_buckets"] == ["morning", "noon", "evening"]
    assert summary["open_buckets"] == []
    assert summary["any_open"] is False

    offer = negotiate_slot("rad_mri_01", "2026-12-19")
    assert offer["ok"] is True
    assert offer["available"] is True
    assert offer["requested_date"] == "2026-12-19"
    assert offer["offered_date"] == "2026-12-20"
    assert offer["offered_time"] == "08:30"
    assert offer["offered_bucket"] == "morning"
    assert offer["spillover_next_day"] is True
    assert offer["needs_user_confirmation"] is True

    # Preferred window honored on spillover day when available
    noon_offer = negotiate_slot("rad_mri_01", "2026-12-19", preferred_window="noon")
    assert noon_offer["spillover_next_day"] is True
    assert noon_offer["offered_date"] == "2026-12-20"
    assert noon_offer["offered_time"] == "12:30"
    assert noon_offer["offered_bucket"] == "noon"


def test_atomic_book_slot_and_double_booking_rejection():
    first = book_slot(
        provider_id="doc_cardio_01",
        date="2026-12-19",
        time="12:30",
        patient_name="Aarav Deshpande",
        age=42,
        location="Kothrud, Pune",
        phone="9876543210",
    )
    assert first["ok"] is True
    assert first["status"] == "CONFIRMED"
    assert first["booking_id"].startswith("GV-2026-")
    assert first["provider_id"] == "doc_cardio_01"
    assert first["date"] == "2026-12-19"
    assert first["time"] == "12:30"
    assert first["bucket"] == "noon"
    assert first["patient_name"] == "Aarav Deshpande"

    # Double booking the same slot must be rejected gracefully
    second = book_slot(
        provider_id="doc_cardio_01",
        date="2026-12-19",
        time="12:30",
        patient_name="Priya Joshi",
        age=36,
        location="Baner, Pune",
        phone="9822012345",
    )
    assert second["ok"] is False
    assert second["error"] == "slot_already_booked"

    # Now Dr. Kulkarni has all 3 buckets full on 2026-12-19, so negotiation spills to 2026-12-20
    after_summary = summarize_day_buckets("doc_cardio_01", "2026-12-19")
    assert after_summary["any_open"] is False
    assert after_summary["full_buckets"] == ["morning", "noon", "evening"]

    spillover = negotiate_slot("doc_cardio_01", "2026-12-19")
    assert spillover["spillover_next_day"] is True
    assert spillover["offered_date"] == "2026-12-20"
    assert spillover["offered_time"] == "09:30"


def test_concurrent_book_slot_prevents_double_booking():
    def attempt(idx: int):
        return book_slot(
            provider_id="doc_ortho_01",
            date="2026-12-19",
            time="10:30",
            patient_name=f"Patient {idx}",
            age=30 + idx,
            location="Shivajinagar, Pune",
            phone=f"987654321{idx % 10}",
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(6)))

    successes = [r for r in results if r["ok"]]
    failures = [r for r in results if not r["ok"]]
    assert len(successes) == 1
    assert len(failures) == 5
    assert all(r["error"] == "slot_already_booked" for r in failures)


def test_unknown_provider_and_invalid_slot():
    missing_provider = summarize_day_buckets("doc_unknown_99", "2026-12-19")
    assert missing_provider["ok"] is False
    assert missing_provider["error"] == "provider_not_found"

    missing_slot = book_slot(
        provider_id="doc_cardio_01",
        date="2026-12-19",
        time="23:45",
        patient_name="Test Patient",
        age=28,
        location="Pune",
        phone="9876543210",
    )
    assert missing_slot["ok"] is False
    assert missing_slot["error"] == "slot_not_found"

