"""Tests for optional Google Calendar sync and RFC 5545 .ics fallback."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.calendar_sync as cal_mod
import app.config as app_config
import app.main as main_mod
from app.calendar_sync import build_ics_content, create_calendar_event
from app.scheduler import book_slot
from app.voice_bridge import execute_guarded_live_tool

client = TestClient(main_mod.app)


@pytest.fixture(autouse=True)
def _reset_app():
    client.post("/reset")
    yield
    client.post("/reset")


def test_create_calendar_event_ics_fallback_when_disabled_or_missing_creds(monkeypatch):
    booking = {
        "booking_id": "GV-2026-AB12",
        "provider_name": "Dr. Rohan Kulkarni",
        "department": "Cardiology",
        "date": "2026-12-19",
        "time": "12:30",
    }

    monkeypatch.setattr(app_config, "GOOGLE_CALENDAR_ENABLED", False)
    res_off = create_calendar_event(booking)
    assert res_off == {
        "synced": False,
        "mode": "ics_fallback",
        "ics_url": "/booking/GV-2026-AB12/ics",
    }

    # Even if enabled, missing credentials fall back gracefully
    monkeypatch.setattr(app_config, "GOOGLE_CALENDAR_ENABLED", True)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    res_missing = create_calendar_event(booking)
    assert res_missing["synced"] is False
    assert res_missing["mode"] == "ics_fallback"
    assert res_missing["ics_url"] == "/booking/GV-2026-AB12/ics"


def test_build_ics_content_is_valid_rfc5545_with_ist_and_prep_note():
    rad_booking = book_slot(
        provider_id="rad_ct_01",
        date="2026-12-19",
        time="13:00",
        patient_name="Snehal Patil",
        age=35,
        location="Viman Nagar, Pune",
        phone="9876543210",
    )
    assert rad_booking["ok"] is True
    bid = rad_booking["booking_id"]

    ics = build_ics_content(rad_booking)
    assert "BEGIN:VCALENDAR\r\n" in ics
    assert "VERSION:2.0\r\n" in ics
    assert "BEGIN:VTIMEZONE\r\n" in ics
    assert "TZID:Asia/Kolkata\r\n" in ics
    assert "BEGIN:VEVENT\r\n" in ics
    assert f"UID:{bid}@gavion-vaani.local\r\n" in ics
    assert "DTSTART;TZID=Asia/Kolkata:20261219T130000\r\n" in ics
    assert "DTEND;TZID=Asia/Kolkata:20261219T133000\r\n" in ics
    assert "SUMMARY:Appointment: CT Scan (128-Slice) (Radiology - CT)\r\n" in ics
    assert "LOCATION:Sahyadri Multi-Specialty Hospital\\, Pune\\, Radiology - CT\r\n" in ics
    assert f"Booking ID: {bid}" in ics
    assert f"/qr/{bid}" in ics
    assert "4 hours fasting required" in ics
    assert "END:VEVENT\r\nEND:VCALENDAR\r\n" in ics


def test_download_ics_endpoint_and_404():
    booking = book_slot(
        provider_id="doc_cardio_01",
        date="2026-12-19",
        time="12:30",
        patient_name="Aarav Deshpande",
        age=42,
        location="Kothrud, Pune",
        phone="9876543210",
    )
    bid = booking["booking_id"]

    resp = client.get(f"/booking/{bid}/ics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/calendar")
    assert "attachment" in resp.headers["content-disposition"]
    assert f"{bid}.ics" in resp.headers["content-disposition"]
    assert "DTSTART;TZID=Asia/Kolkata:20261219T123000" in resp.text

    missing = client.get("/booking/GV-2026-0000/ics")
    assert missing.status_code == 404


def test_chat_and_voice_booking_responses_attach_calendar_info(monkeypatch):
    monkeypatch.setattr(app_config, "GOOGLE_CALENDAR_ENABLED", False)

    responses = [
        SimpleNamespace(
            id="int_c1",
            output_text=None,
            steps=[
                SimpleNamespace(
                    type="function_call",
                    id="c_c1",
                    name="book_slot",
                    arguments={
                        "provider_id": "doc_cardio_01",
                        "date": "2026-12-19",
                        "time": "12:30",
                        "patient_name": "Aarav Deshpande",
                        "age": 42,
                        "location": "Kothrud, Pune",
                        "phone": "9876543210",
                    },
                )
            ],
        ),
        SimpleNamespace(
            id="int_c2",
            output_text="Confirmed 12:30 with Dr. Kulkarni.",
            steps=[],
        ),
    ]
    fake_client = SimpleNamespace(
        interactions=SimpleNamespace(create=lambda **kw: responses.pop(0))
    )
    monkeypatch.setattr(main_mod, "get_genai_client", lambda: fake_client)

    r = client.post(
        "/chat",
        json={"session_id": "cal_sess", "message": "Book 12:30"},
    )
    assert r.status_code == 200
    chat_booking = r.json()["booking"]
    assert chat_booking["calendar"] == {
        "synced": False,
        "mode": "ics_fallback",
        "ics_url": f"/booking/{chat_booking['booking_id']}/ics",
    }

    voice_state = {"caller_phone": None, "booking_id": None, "last_booking": None}
    voice_booking = execute_guarded_live_tool(
        "book_slot",
        {
            "provider_id": "doc_gen_01",
            "date": "2026-12-19",
            "time": "12:00",
            "patient_name": "Priya Joshi",
            "age": 29,
            "location": "Baner, Pune",
            "phone": "9822012345",
        },
        voice_state,
    )
    assert voice_booking["ok"] is True
    assert voice_booking["calendar"]["mode"] == "ics_fallback"
    assert voice_booking["calendar"]["ics_url"] == f"/booking/{voice_booking['booking_id']}/ics"

