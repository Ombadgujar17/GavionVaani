"""Tests for plug-and-play WhatsApp/SMS notifier adapter and booking flow integration."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.config as app_config
import app.main as main_mod
import app.notifier as notifier_mod
from app.notifier import send_booking_confirmation
from app.scheduler import book_slot
from app.voice_bridge import execute_guarded_live_tool

client = TestClient(main_mod.app)


@pytest.fixture(autouse=True)
def _reset_app():
    client.post("/reset")
    yield
    client.post("/reset")


def test_demo_preview_formatting_for_doctor_and_radiology(monkeypatch):
    monkeypatch.setattr(app_config, "ENABLE_WHATSAPP", False)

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
    qr_url = f"/qr/{rad_booking['booking_id']}"
    notif = send_booking_confirmation(rad_booking, qr_url)

    assert notif["sent"] is False
    assert notif["mode"] == "demo_preview"
    assert notif["to"] == "9876543210"
    preview = notif["preview_text"]
    assert "Snehal Patil" in preview
    assert "CT Scan (128-Slice)" in preview
    assert "2026-12-19" in preview
    assert "13:00" in preview
    assert rad_booking["booking_id"] in preview
    assert qr_url in preview
    assert "4 hours fasting required" in preview


def test_enabled_provider_hook_and_non_blocking_error_handling(monkeypatch):
    monkeypatch.setattr(app_config, "ENABLE_WHATSAPP", True)

    sample_booking = {
        "booking_id": "GV-2026-ABCD",
        "hospital": "Sahyadri Multi-Specialty Hospital, Pune",
        "patient_name": "Rohan Joshi",
        "provider_name": "Dr. Meera Joshi",
        "department": "General Medicine",
        "date": "2026-12-19",
        "time": "12:00",
        "phone": "9876543210",
        "prep_note": None,
    }

    # Default placeholder hook
    stub_res = send_booking_confirmation(sample_booking, "/qr/GV-2026-ABCD")
    assert stub_res["sent"] is False
    assert stub_res["mode"] == "provider_stub"
    assert stub_res["to"] == "9876543210"

    # Provider exception must never crash or block booking
    def _boom(**kwargs):
        raise RuntimeError("Upstream WhatsApp gateway timeout")

    monkeypatch.setattr(notifier_mod, "_send_via_provider", _boom)
    err_res = send_booking_confirmation(sample_booking, "/qr/GV-2026-ABCD")
    assert err_res["sent"] is False
    assert err_res["mode"] == "provider_error"
    assert "Upstream WhatsApp gateway timeout" in err_res["error"]
    assert "GV-2026-ABCD" in err_res["preview_text"]


def test_chat_and_voice_booking_flows_include_notification(monkeypatch):
    monkeypatch.setattr(app_config, "ENABLE_WHATSAPP", False)

    # 1. /chat booking flow
    responses = [
        SimpleNamespace(
            id="int_n1",
            output_text=None,
            steps=[
                SimpleNamespace(
                    type="function_call",
                    id="c_n1",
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
            id="int_n2",
            output_text="Booked 12:30 with Dr. Kulkarni!",
            steps=[],
        ),
    ]
    fake_client = SimpleNamespace(
        interactions=SimpleNamespace(create=lambda **kw: responses.pop(0))
    )
    monkeypatch.setattr(main_mod, "get_genai_client", lambda: fake_client)

    r = client.post(
        "/chat",
        json={"session_id": "notif_sess", "message": "Book 12:30 please"},
    )
    assert r.status_code == 200
    booking = r.json()["booking"]
    assert booking is not None
    assert booking["notification"]["mode"] == "demo_preview"
    assert booking["notification"]["sent"] is False
    assert booking["booking_id"] in booking["notification"]["preview_text"]

    # 2. /ws/voice guarded tool callback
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
    assert voice_booking["notification"]["mode"] == "demo_preview"
    assert voice_booking["notification"]["to"] == "9822012345"
    assert voice_booking["booking_id"] in voice_booking["notification"]["preview_text"]

