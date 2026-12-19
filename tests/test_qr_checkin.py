"""Tests for unique booking IDs, QR code generation, idempotent check-in, and /bookings."""

import re

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app.scheduler import book_slot

client = TestClient(main_mod.app)


@pytest.fixture(autouse=True)
def _reset_app():
    client.post("/reset")
    yield
    client.post("/reset")


def _create_sample_booking() -> dict:
    booking = book_slot(
        provider_id="doc_cardio_01",
        date="2026-12-19",
        time="12:30",
        patient_name="Aarav Deshpande",
        age=42,
        location="Kothrud, Pune",
        phone="9876543210",
    )
    assert booking["ok"] is True
    return booking


def test_booking_generates_unique_id_and_qr_payload():
    b1 = _create_sample_booking()
    assert re.fullmatch(r"GV-2026-[A-F0-9]{4}", b1["booking_id"])
    assert b1["status"] == "CONFIRMED"
    assert b1["arrived_at"] is None
    assert b1["qr_payload"]["booking_id"] == b1["booking_id"]
    assert b1["qr_payload"]["provider_id"] == "doc_cardio_01"
    assert b1["qr_payload"]["date"] == "2026-12-19"
    assert b1["qr_payload"]["time"] == "12:30"
    assert b1["qr_payload"]["dept"] == "Cardiology"
    assert isinstance(b1["qr_payload"]["sig"], str) and len(b1["qr_payload"]["sig"]) == 16

    b2 = book_slot(
        provider_id="doc_gen_01",
        date="2026-12-19",
        time="12:00",
        patient_name="Priya Joshi",
        age=29,
        location="Baner, Pune",
        phone="9822012345",
    )
    assert b2["ok"] is True
    assert b2["booking_id"] != b1["booking_id"]


def test_get_qr_returns_png_and_404_for_unknown():
    booking = _create_sample_booking()
    resp = client.get(f"/qr/{booking['booking_id']}")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/png")
    # PNG magic header
    assert resp.content[:8] == b"\x89PNG\r\n\x1a\n"

    missing = client.get("/qr/GV-2026-0000")
    assert missing.status_code == 404


def test_checkin_transitions_and_is_idempotent():
    booking = _create_sample_booking()
    bid = booking["booking_id"]

    # First check-in -> CONFIRMED -> CHECKED_IN
    first = client.post(f"/checkin/{bid}")
    assert first.status_code == 200
    d1 = first.json()
    assert d1["ok"] is True
    assert d1["status"] == "CHECKED_IN"
    assert d1["booking_id"] == bid
    assert d1["arrived_at"] is not None
    assert d1["booking"]["status"] == "CHECKED_IN"

    # Second check-in -> idempotent ALREADY_CHECKED_IN
    second = client.post(f"/checkin/{bid}")
    assert second.status_code == 200
    d2 = second.json()
    assert d2["ok"] is True
    assert d2["status"] == "ALREADY_CHECKED_IN"
    assert d2["booking_id"] == bid
    assert d2["arrived_at"] == d1["arrived_at"]

    # Unknown booking -> 404
    unknown = client.post("/checkin/GV-2026-0000")
    assert unknown.status_code == 404


def test_get_bookings_lists_active_and_checked_in_counts():
    b1 = _create_sample_booking()
    b2 = book_slot(
        provider_id="doc_gen_01",
        date="2026-12-19",
        time="12:00",
        patient_name="Priya Joshi",
        age=29,
        location="Baner, Pune",
        phone="9822012345",
    )
    assert b2["ok"] is True

    client.post(f"/checkin/{b1['booking_id']}")

    resp = client.get("/bookings")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert data["checked_in"] == 1
    ids = {b["booking_id"] for b in data["bookings"]}
    assert ids == {b1["booking_id"], b2["booking_id"]}

