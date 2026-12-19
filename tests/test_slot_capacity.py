"""Tests for multi-patient slot capacity, queue-position tracking, and heads-up messaging."""

from fastapi.testclient import TestClient

import app.main as main_mod
from app.notifier import send_booking_confirmation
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


def test_shared_doctor_slot_supports_four_bookings_and_rejects_fifth():
    # Dr. Meera Joshi (doc_gen_01) evening 16:30 has default doctor capacity=4
    summary0 = summarize_day_buckets("doc_gen_01", "2026-12-19")
    ev0 = summary0["buckets"]["evening"]
    assert ev0["capacity"] == 4
    assert ev0["booked_count"] == 0
    assert ev0["remaining_spots"] == 4
    assert ev0["is_full"] is False

    # Negotiate evening before booking -> next_queue_position=1, patients_ahead=0
    neg0 = negotiate_slot("doc_gen_01", "2026-12-19", preferred_window="evening")
    assert neg0["capacity"] == 4
    assert neg0["booked_count"] == 0
    assert neg0["remaining_spots"] == 4
    assert neg0["next_queue_position"] == 1
    assert neg0["patients_ahead"] == 0

    for idx in range(1, 5):
        res = book_slot(
            provider_id="doc_gen_01",
            date="2026-12-19",
            time="16:30",
            patient_name=f"Patient {idx}",
            age=30 + idx,
            location="Kothrud, Pune",
            phone=f"987654321{idx}",
        )
        assert res["ok"] is True
        assert res["status"] == "CONFIRMED"
        assert res["capacity"] == 4
        assert res["booked_count"] == idx
        assert res["queue_position"] == idx
        assert res["patients_ahead"] == idx - 1
        assert res["remaining_spots"] == 4 - idx
        assert "queue" in res["queue_heads_up"].lower()

        if idx == 2:
            assert "1 patient is ahead" in res["queue_heads_up"]
            notif = send_booking_confirmation(res, f"/qr/{res['booking_id']}")
            assert "1 patient is ahead" in notif["preview_text"]

    # After 4 bookings, evening bucket is now full
    summary4 = summarize_day_buckets("doc_gen_01", "2026-12-19")
    ev4 = summary4["buckets"]["evening"]
    assert ev4["booked_count"] == 4
    assert ev4["remaining_spots"] == 0
    assert ev4["is_full"] is True
    assert "evening" in summary4["full_buckets"]

    # 5th booking on 16:30 is rejected
    fifth = book_slot(
        provider_id="doc_gen_01",
        date="2026-12-19",
        time="16:30",
        patient_name="Patient 5",
        age=40,
        location="Baner, Pune",
        phone="9876543219",
    )
    assert fifth["ok"] is False
    assert fifth["error"] == "slot_already_booked"
    assert fifth["capacity"] == 4
    assert fifth["booked_count"] == 4


def test_radiology_remains_single_capacity():
    summary = summarize_day_buckets("rad_ct_01", "2026-12-19")
    assert summary["buckets"]["noon"]["capacity"] == 1
    assert summary["buckets"]["noon"]["remaining_spots"] == 1

    first = book_slot(
        provider_id="rad_ct_01",
        date="2026-12-19",
        time="13:00",
        patient_name="Snehal Patil",
        age=35,
        location="Viman Nagar, Pune",
        phone="9876543210",
    )
    assert first["ok"] is True
    assert first["capacity"] == 1
    assert first["queue_position"] == 1
    assert first["patients_ahead"] == 0
    assert first["remaining_spots"] == 0

    second = book_slot(
        provider_id="rad_ct_01",
        date="2026-12-19",
        time="13:00",
        patient_name="Rohan Joshi",
        age=36,
        location="Baner, Pune",
        phone="9822012345",
    )
    assert second["ok"] is False
    assert second["error"] == "slot_already_booked"


def test_ui_portals_render_capacity_and_queue_hooks():
    index_html = client.get("/book").text
    assert "confQueueBox" in index_html
    assert "queue_heads_up" in index_html

    client.post("/hospital/login", json={"username": "admin", "password": "admin"})
    hospital_html = client.get("/hospital").text
    assert "booked_count" in hospital_html
    assert "capBadge" in hospital_html

