"""Tests for live rolling 7-day IST window and on-demand slot auto-provisioning."""

from fastapi.testclient import TestClient

import app.main as main_mod
import app.scheduler as sched_mod
from app.scheduler import (
    book_slot,
    get_rolling_week_dates,
    negotiate_slot,
    reset_scheduler,
    summarize_day_buckets,
)

client = TestClient(main_mod.app)


def setup_function():
    reset_scheduler()


def teardown_function():
    reset_scheduler()


def test_rolling_week_rolls_across_ist_midnight_and_auto_provisions(monkeypatch):
    # Day 1: 2026-12-19 -> 2026-12-19..2026-12-25
    monkeypatch.setattr(sched_mod, "get_today_ist", lambda: "2026-12-19")
    monkeypatch.setattr(main_mod, "get_today_ist", lambda: "2026-12-19")

    week1 = get_rolling_week_dates()
    assert week1 == [
        "2026-12-19",
        "2026-12-20",
        "2026-12-21",
        "2026-12-22",
        "2026-12-23",
        "2026-12-24",
        "2026-12-25",
    ]

    # Seed overrides on 2026-12-19 are preserved
    kulkarni_19 = summarize_day_buckets("doc_cardio_01", "2026-12-19")
    assert kulkarni_19["full_buckets"] == ["morning", "evening"]
    assert kulkarni_19["open_slots"]["noon"] == ["12:30"]
    mri_19 = summarize_day_buckets("rad_mri_01", "2026-12-19")
    assert mri_19["any_open"] is False

    # 2026-12-26 is outside Day 1's 7-day window, so not auto-provisioned yet
    outside = summarize_day_buckets("doc_cardio_01", "2026-12-26")
    assert outside["any_open"] is False

    # Day 2 (after 12:00 AM IST): 2026-12-20 -> 2026-12-20..2026-12-26
    monkeypatch.setattr(sched_mod, "get_today_ist", lambda: "2026-12-20")
    monkeypatch.setattr(main_mod, "get_today_ist", lambda: "2026-12-20")

    week2 = get_rolling_week_dates()
    assert week2 == [
        "2026-12-20",
        "2026-12-21",
        "2026-12-22",
        "2026-12-23",
        "2026-12-24",
        "2026-12-25",
        "2026-12-26",
    ]

    # Newly rolled day 2026-12-26 auto-provisions default morning/noon/evening slots
    doc_26 = summarize_day_buckets("doc_cardio_01", "2026-12-26")
    assert doc_26["any_open"] is True
    assert doc_26["open_buckets"] == ["morning", "noon", "evening"]
    assert doc_26["buckets"]["morning"]["capacity"] == 4
    assert doc_26["weekday"] == "Saturday"

    rad_26 = summarize_day_buckets("rad_mri_01", "2026-12-26")
    assert rad_26["any_open"] is True
    assert rad_26["buckets"]["morning"]["capacity"] == 1

    # Can negotiate and book on auto-provisioned 2026-12-26
    offer = negotiate_slot("doc_cardio_01", "2026-12-26", preferred_window="noon")
    assert offer["available"] is True
    assert offer["offered_date"] == "2026-12-26"
    assert offer["offered_time"] == "12:30"

    booked = book_slot(
        provider_id="doc_cardio_01",
        date="2026-12-26",
        time="12:30",
        patient_name="Aarav Deshpande",
        age=42,
        location="Kothrud, Pune",
        phone="9876543210",
    )
    assert booked["ok"] is True
    assert booked["status"] == "CONFIRMED"
    assert booked["date"] == "2026-12-26"

    # /health and /providers reflect rolled window dynamically without restart
    health = client.get("/health").json()
    assert health["today"] == "2026-12-20"
    assert health["available_dates"] == week2

    providers = client.get("/providers").json()
    assert providers["today"] == "2026-12-20"
    assert providers["available_dates"] == week2
    kulkarni_prov = next(d for d in providers["doctors"] if d["id"] == "doc_cardio_01")
    assert "2026-12-26" in kulkarni_prov["buckets_by_date"]


def test_ui_has_no_hardcoded_dates_and_builds_dynamic_strip():
    client.post("/hospital/login", json={"username": "admin", "password": "admin"})
    hospital_html = client.get("/hospital").text
    assert "dateStrip" in hospital_html
    assert "available_dates" in hospital_html
    assert "2026-12-19" not in hospital_html
    assert "2026-12-20" not in hospital_html

    index_html = client.get("/").text
    assert "2026-12-19" not in index_html

