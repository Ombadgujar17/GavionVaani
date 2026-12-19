"""Tests for doctor holiday/leave edge case (ON_LEAVE blocking, spillover, and UI)."""

from fastapi.testclient import TestClient

import app.main as main_mod
from app.prompts import SYSTEM_PROMPT
from app.scheduler import (
    book_slot,
    negotiate_slot,
    reset_scheduler,
    summarize_day_buckets,
)

client = TestClient(main_mod.app)


def setup_function():
    reset_scheduler()


def teardown_function():
    reset_scheduler()


def test_summarize_day_buckets_returns_on_leave_for_2026_12_22():
    res = summarize_day_buckets("doc_cardio_01", "2026-12-22")
    assert res["ok"] is True
    assert res["status"] == "ON_LEAVE"
    assert res["on_leave"] is True
    assert res["reason"] == "On Leave / Holiday"
    assert res["open_slots"] == []
    assert res["booked_slots"] == []
    assert res["full_buckets"] == ["morning", "noon", "evening"]
    assert res["any_open"] is False


def test_book_slot_strictly_rejects_leave_day():
    res = book_slot(
        provider_id="doc_cardio_01",
        date="2026-12-22",
        time="12:30",
        patient_name="Aarav Deshpande",
        age=42,
        location="Kothrud, Pune",
        phone="9876543210",
    )
    assert res["ok"] is False
    assert res["status"] == "PROVIDER_ON_LEAVE"
    assert res["reason"] == "On Leave / Holiday"
    assert res["next_available_date"] == "2026-12-23"


def test_negotiate_slot_skips_leave_day_and_lands_on_next_working_day():
    offer = negotiate_slot("doc_cardio_01", "2026-12-22")
    assert offer["ok"] is True
    assert offer["available"] is True
    assert offer["on_leave"] is True
    assert offer["leave_reason"] == "On Leave / Holiday"
    assert offer["spillover_next_day"] is True
    assert offer["offered_date"] == "2026-12-23"
    assert offer["offered_weekday"] == "Wednesday"
    assert offer["offered_time"] == "09:30"


def test_providers_api_prompt_and_hospital_ui_include_leave_handling():
    prov = client.get("/providers").json()
    kulkarni = next(d for d in prov["doctors"] if d["id"] == "doc_cardio_01")
    assert kulkarni["unavailable_dates"]["2026-12-22"] == "On Leave / Holiday"

    assert "ON_LEAVE" in SYSTEM_PROMPT
    assert "PROVIDER_ON_LEAVE" in SYSTEM_PROMPT

    client.post("/hospital/login", json={"username": "admin", "password": "admin"})
    hospital_html = client.get("/hospital").text
    assert "unavailable_dates" in hospital_html
    assert "leaveBanner" in hospital_html

